use std::{convert::Infallible, future::Future, io, net::SocketAddr, time::Duration};

use axum::{
    Router,
    body::Body,
    http::{Request, StatusCode},
    response::Response,
};
use hyper::{body::Incoming, server::conn::http1, service::service_fn};
use hyper_util::{
    rt::{TokioIo, TokioTimer},
    service::TowerToHyperService,
};
use tokio::{
    net::{TcpListener, TcpStream},
    sync::watch,
    task::JoinSet,
};

use crate::{gateway::SocketPeer, gateway_config::Config};

#[derive(Clone, Copy)]
struct Limits {
    header: Duration,
    read: Duration,
    write: Duration,
    idle: Duration,
    shutdown: Duration,
}

/// Serve until the signal arrives, then drop the listening socket and allow
/// existing HTTP exchanges to finish within the bound. Upgraded connections
/// keep relaying while HTTP drains and do not extend the shutdown, like Go's
/// `http.Server.Shutdown` after hijack.
pub async fn run(cfg: Config) -> Result<(), Box<dyn std::error::Error>> {
    let limits = Limits {
        header: cfg.read_header_timeout,
        read: cfg.read_timeout,
        write: cfg.write_timeout,
        idle: cfg.idle_timeout,
        shutdown: cfg.shutdown_timeout,
    };
    let port = cfg.port;
    let router = crate::gateway::router(cfg).await?;
    #[cfg(unix)]
    {
        use tokio::signal::unix::{SignalKind, signal};
        let mut terminate = signal(SignalKind::terminate())?;
        let mut interrupt = signal(SignalKind::interrupt())?;
        let listener = TcpListener::bind(SocketAddr::from(([0, 0, 0, 0], port))).await?;
        serve(listener, router, limits, async {
            tokio::select! { _ = terminate.recv() => {}, _ = interrupt.recv() => {} }
        })
        .await?;
    }
    #[cfg(not(unix))]
    {
        let listener = TcpListener::bind(SocketAddr::from(([0, 0, 0, 0], port))).await?;
        serve(listener, router, limits, async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await?;
    }
    Ok(())
}

async fn serve(
    listener: TcpListener,
    router: Router,
    limits: Limits,
    stop: impl Future<Output = ()>,
) -> io::Result<()> {
    let (drain, subscribed) = watch::channel(false);
    let mut connections = JoinSet::new();
    tokio::pin!(stop);
    loop {
        tokio::select! {
            biased;
            _ = &mut stop => break,
            _ = connections.join_next(), if !connections.is_empty() => {},
            accepted = listener.accept() => match accepted {
                Ok((stream, peer)) => {
                    let _ = stream.set_nodelay(true);
                    connections.spawn(connection(stream, peer, router.clone(), limits, subscribed.clone()));
                }
                Err(error) => {
                    let message = error.to_string();
                    crate::gateway::log::error(
                        "HTTP accept failed; backing off",
                        &[("error", crate::gateway::log::Field::Str(&message))],
                    );
                    tokio::select! {
                        biased;
                        _ = &mut stop => break,
                        _ = tokio::time::sleep(Duration::from_millis(100)) => {}
                    }
                }
            }
        }
    }
    drop(listener);
    drain.send_replace(true);
    if tokio::time::timeout(limits.shutdown, async {
        while connections.join_next().await.is_some() {}
    })
    .await
    .is_err()
    {
        connections.shutdown().await;
        return Err(io::Error::new(
            io::ErrorKind::TimedOut,
            "HTTP shutdown did not finish in time, connections closed",
        ));
    }
    Ok(())
}

async fn connection(
    stream: TcpStream,
    peer: SocketAddr,
    router: Router,
    limits: Limits,
    mut drain: watch::Receiver<bool>,
) {
    let router = TowerToHyperService::new(router);
    let service = service_fn(move |request: Request<Incoming>| {
        use hyper::service::Service;
        let router = router.clone();
        async move {
            let (mut parts, body) = request.into_parts();
            parts.extensions.insert(SocketPeer(peer.ip()));
            parts.extensions.insert(ReadTimeout(limits.read));
            let request = Request::from_parts(parts, Body::new(body));
            match tokio::time::timeout(limits.write, router.call(request)).await {
                Ok(response) => response,
                Err(_) => {
                    let mut res = Response::new(Body::empty());
                    *res.status_mut() = StatusCode::GATEWAY_TIMEOUT;
                    Ok::<_, Infallible>(res)
                }
            }
        }
    });
    let conn = http1::Builder::new()
        .timer(TokioTimer::new())
        .header_read_timeout(limits.header.min(limits.idle))
        .serve_connection(TokioIo::new(stream), service)
        .with_upgrades();
    tokio::pin!(conn);
    tokio::select! {
        _ = conn.as_mut() => {},
        _ = async { let _ = drain.wait_for(|&stopping| stopping).await; } => {
            conn.as_mut().graceful_shutdown();
            let _ = conn.await;
        }
    }
}

#[derive(Clone, Copy)]
pub(crate) struct ReadTimeout(pub Duration);
