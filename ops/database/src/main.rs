mod catalog;

use sqlx::{
    Connection, PgConnection,
    postgres::{PgConnectOptions, PgSslMode},
};
use std::{env, process::ExitCode, time::Duration};
use url::Url;

type Result<T> = std::result::Result<T, &'static str>;

struct Service {
    anchor: &'static str,
    migrations: &'static [(i64, &'static str)],
}

fn service(name: &str) -> Result<Service> {
    let (anchor, migrations) = match name {
        "identity" => ("tenant_members", catalog::IDENTITY),
        "academic" => ("class_schedules", catalog::ACADEMIC),
        "billing" => ("transactions", catalog::BILLING),
        "chat" => ("conversations", catalog::CHAT),
        _ => return Err("unknown service"),
    };
    Ok(Service { anchor, migrations })
}

fn options(raw: &str, database: &str) -> Result<PgConnectOptions> {
    let url = Url::parse(raw).map_err(|_| "invalid DATABASE_URL")?;
    if !matches!(url.scheme(), "postgres" | "postgresql")
        || url.host_str().is_none()
        || url.username().is_empty()
        || database.is_empty()
        || database.contains('/')
        || url.fragment().is_some()
        || url
            .query_pairs()
            .any(|(key, _)| key != "sslmode" && key != "sslrootcert")
    {
        return Err("invalid DATABASE_URL");
    }
    let options = raw
        .parse::<PgConnectOptions>()
        .map_err(|_| "invalid DATABASE_URL")?;
    if options.get_database() != Some(database) {
        return Err("database mismatch");
    }
    match options.get_ssl_mode() {
        PgSslMode::VerifyFull => Ok(options),
        PgSslMode::Disable
            if options.get_socket().is_some()
                || matches!(options.get_host(), "127.0.0.1" | "::1") =>
        {
            Ok(options)
        }
        _ => Err("use sslmode=verify-full or sslmode=disable with a local proxy or socket"),
    }
}

async fn connect(database: &str) -> Result<PgConnection> {
    let raw = env::var("DATABASE_URL").map_err(|_| "DATABASE_URL required")?;
    let options = options(&raw, database)?;
    let mut conn = tokio::time::timeout(
        Duration::from_secs(10),
        PgConnection::connect_with(&options),
    )
    .await
    .map_err(|_| "connection timeout")?
    .map_err(|_| "connection failed")?;
    let actual: String = sqlx::query_scalar("SELECT current_database()")
        .fetch_one(&mut conn)
        .await
        .map_err(|_| "database check failed")?;
    if actual != database {
        return Err("database mismatch");
    }
    // Match the legacy PostgreSQL driver lock for the public schema and URL path.
    let key = crc32fast::hash(format!("public\0schema_migrations\0/{database}").as_bytes())
        .wrapping_mul(1486364155);
    let locked: bool = sqlx::query_scalar("SELECT pg_try_advisory_lock($1)")
        .bind(i64::from(key))
        .fetch_one(&mut conn)
        .await
        .map_err(|_| "lock failed")?;
    if !locked {
        return Err("database busy");
    }
    sqlx::raw_sql("SET search_path = public; SET lock_timeout = '10s'; SET TIME ZONE 'UTC'")
        .execute(&mut conn)
        .await
        .map_err(|_| "session setup failed")?;
    Ok(conn)
}

async fn current(conn: &mut PgConnection, service: &Service) -> Result<Option<i64>> {
    let tables: Vec<String> =
        sqlx::query_scalar("SELECT tablename::text FROM pg_tables WHERE schemaname = 'public'")
            .fetch_all(&mut *conn)
            .await
            .map_err(|_| "schema check failed")?;
    let has = |name: &str| tables.iter().any(|table| table == name);
    let anchors = [
        "tenant_members",
        "class_schedules",
        "transactions",
        "conversations",
    ];
    let initialized = has(service.anchor);
    if anchors
        .iter()
        .any(|anchor| *anchor != service.anchor && has(anchor))
        || (!initialized && tables.iter().any(|table| table != "schema_migrations"))
    {
        return Err("unexpected service schema");
    }
    if !has("schema_migrations") {
        if initialized {
            return Err("missing migration ledger");
        }
        return Ok(None);
    }
    let rows: Vec<(i64, bool)> =
        sqlx::query_as("SELECT version, dirty FROM public.schema_migrations")
            .fetch_all(&mut *conn)
            .await
            .map_err(|_| "invalid migration ledger")?;
    match rows.as_slice() {
        [(_, true)] => Err("dirty migration ledger"),
        [] if !initialized => Ok(None),
        [(version, false)]
            if initialized && service.migrations.iter().any(|(v, _)| v == version) =>
        {
            Ok(Some(*version))
        }
        _ => Err("unknown or inconsistent migration ledger"),
    }
}

async fn migrate(conn: &mut PgConnection, service: &Service) -> Result<()> {
    let previous = current(conn, service).await?;
    for &(version, sql) in service.migrations {
        if previous.is_some_and(|v| version <= v) {
            continue;
        }
        println!("applying version {version}");
        let mut tx = conn.begin().await.map_err(|_| "begin failed")?;
        if previous.is_none() && version == service.migrations[0].0 {
            sqlx::query("CREATE TABLE IF NOT EXISTS public.schema_migrations (version bigint NOT NULL PRIMARY KEY, dirty boolean NOT NULL)")
                .execute(&mut *tx).await.map_err(|_| "ledger creation failed")?;
        }
        sqlx::raw_sql(sql)
            .execute(&mut *tx)
            .await
            .map_err(|_| "migration failed; transaction rolled back")?;
        sqlx::query("DELETE FROM public.schema_migrations")
            .execute(&mut *tx)
            .await
            .map_err(|_| "ledger update failed")?;
        sqlx::query("INSERT INTO public.schema_migrations (version, dirty) VALUES ($1, false)")
            .bind(version)
            .execute(&mut *tx)
            .await
            .map_err(|_| "ledger update failed")?;
        tx.commit()
            .await
            .map_err(|_| "commit failed; inspect ledger before retry")?;
    }
    println!("ready at version {}", service.migrations.last().unwrap().0);
    Ok(())
}

async fn seed_identity(conn: &mut PgConnection, service: &Service) -> Result<()> {
    if current(conn, service).await? != service.migrations.last().map(|(v, _)| *v) {
        return Err("migrate identity before seeding");
    }
    let mut tx = conn.begin().await.map_err(|_| "begin failed")?;
    // PostgreSQL treats NULL tenant IDs as distinct in the legacy unique constraint.
    sqlx::query("LOCK TABLE roles IN SHARE ROW EXCLUSIVE MODE")
        .execute(&mut *tx)
        .await
        .map_err(|_| "role lock failed")?;
    let duplicate: bool = sqlx::query_scalar(
        "SELECT EXISTS (SELECT name FROM roles WHERE tenant_id IS NULL
         AND name IN ('Creator', 'Teacher') GROUP BY name HAVING count(*) > 1)",
    )
    .fetch_one(&mut *tx)
    .await
    .map_err(|_| "role check failed")?;
    if duplicate {
        return Err("ambiguous system roles");
    }
    sqlx::raw_sql(include_str!("identity_seed.sql"))
        .execute(&mut *tx)
        .await
        .map_err(|_| "identity seed failed; transaction rolled back")?;
    tx.commit()
        .await
        .map_err(|_| "seed commit failed; inspect roles before retry")?;
    println!("identity bootstrap complete");
    Ok(())
}

async fn run() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    let [command, name, database] = args.as_slice() else {
        return Err(
            "usage: kel-db migrate <identity|academic|billing|chat> <database> | kel-db seed identity <database>",
        );
    };
    if command == "seed" && name != "identity" {
        return Err("seed is only available for identity");
    }
    if command != "seed" && command != "migrate" {
        return Err("unknown command");
    }
    let service = service(name)?;
    let mut conn = connect(database).await?;
    if command == "seed" {
        seed_identity(&mut conn, &service).await
    } else {
        migrate(&mut conn, &service).await
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    match run().await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("kel-db: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reject_unsafe_or_mismatched_targets() {
        for raw in [
            "postgres://user@127.0.0.1/other?sslmode=disable",
            "postgres://user@remote/db?sslmode=disable",
            "postgres://user@remote/db?sslmode=prefer",
            "postgres://user@remote/db?options=-csearch_path=other",
            "postgres://user@remote",
        ] {
            assert!(options(raw, "db").is_err());
        }
        assert!(options("postgres://user@remote/db?sslmode=verify-full", "db").is_ok());
        assert!(service("other").is_err());
    }

    #[test]
    fn catalog_is_strictly_ordered() {
        for name in ["identity", "academic", "billing", "chat"] {
            let migrations = service(name).unwrap().migrations;
            assert!(!migrations.is_empty());
            assert!(migrations.windows(2).all(|pair| pair[0].0 < pair[1].0));
        }
    }
}
