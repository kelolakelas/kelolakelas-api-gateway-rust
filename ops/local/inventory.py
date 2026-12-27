#!/usr/bin/env python3
"""Regenerate Gateway inventory from a pinned, read-only Go git revision.

Inventory entries are not parity evidence. Deferred routes stay explicitly
unmeasured until their owning leaf supplies capture records.
"""
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


MIDDLEWARE = ('scope.public', 'scope.platform', 'scope.parent', 'scope.member', 'scope.credential-only',
              'identity.session', 'redis.fixed-window', 'redis.unavailable', 'cors.request-id',
              'proxy.client-ip', 'logs.sanitization')
PROXY = ('forward.request', 'forward.authority', 'forward.metadata', 'forward.hop-headers',
         'forward.swagger', 'forward.response', 'stream.incremental', 'limit.content-length',
         'limit.chunked', 'error.upstream-down', 'deadline.headers', 'deadline.body',
         'cancel.caller', 'mutation.no-retry', 'callback.raw-bytes')
WS = ('ticket.issue', 'upgrade', 'origin', 'ticket.unauthorized', 'ticket.replay',
      'ticket.expired', 'frames', 'close', 'cancellation', 'backpressure', 'deadline',
      'drain', 'logs', 'chat.unconfigured')
CUTOVER = ('manifest', 'listener-switch')
INTEGRATION = ('drain-active-http', 'drain-active-ws', 'timeout-active', 'nextjs-roundtrip',
               'config-limits', 'coverage-audit')

# Keep the KEL-245 Gateway-owned metadata in the canonical inventory.
LOCAL = {
    '/health': ('src/gateway.rs', 'HTTP liveness response; no upstream requests',
                'Read-only; no SQL, Redis or sink operations'),
    '/ready': ('src/gateway.rs', 'HTTP component readiness; required peers and optional Chat',
               'Read-only HTTP probes and Redis PING'),
    '/swagger': ('src/gateway.rs', 'Permanent redirect to Gateway Swagger index',
                 'Read-only; no SQL, Redis or sink operations'),
    '/swagger/*any': ('src/gateway/assets.rs', 'Embedded Swagger UI and static assets',
                      'Read-only; no SQL, Redis or sink operations'),
    **{f'/{peer.lower()}/swagger/*any': ('src/gateway/proxy.rs', None,
                                        f'Read-only GET of {peer} Swagger; no rate limiter')
       for peer in ('Identity', 'Academic', 'Billing')},
}


def generate(repo, revision):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args], text=True)

    sha = git('rev-parse', '--verify', revision + '^{commit}').strip()
    router = 'internal/delivery/http/router.go'
    source = git('show', sha + ':' + router)
    entries = []
    tenant = False
    for number, line in enumerate(source.splitlines(), 1):
        if 'protected.Use(middleware.RequireTenant())' in line:
            tenant = True
        match = re.search(r'(r|apiV1|protected)\.(GET|POST|PUT|PATCH|DELETE)\("([^"]+)"', line)
        if not match:
            continue
        group, method, route = match.groups()
        route = ('' if group == 'r' else '/api/v1') + route
        guard = 'public'
        if group == 'protected':
            guard = 'jwt+session+tenant' if tenant else 'jwt+session'
        if 'RequirePlatform()' in line:
            guard += '+platform'
        service = re.search(r'ProxyTo(Identity|Academic|Billing|Chat)', line)
        downstream = service[1].lower() if service else 'api-gateway'
        entries.append({'id': 'gateway.http.' + method.lower() + '.' + hashlib.sha256(route.encode()).hexdigest()[:16],
                        'method': method, 'path': route, 'owner': downstream + '-rust',
                        'caller': 'http-client', 'guard': guard, 'goSha': sha,
                        'evidence': f'{router}:{number}', 'status': 'unmeasured',
                        'io': 'HTTP request/response; upstream-owned payload',
                        'state': 'Redis rate limits; downstream SQL/sinks owned by leaf',
                        'errors': ['401/403 guard', '413 body limit', '502 upstream', '504 timeout']})
        if entries[-1]['id'] in ('gateway.http.get.bc60aff0edd71c38', 'gateway.http.post.bc60aff0edd71c38', 'gateway.http.get.0cb42da8eb0ffe03', 'gateway.http.get.cb3ac598036759d0', 'gateway.http.post.cb3ac598036759d0', 'gateway.http.post.94e2c3c299280e16'):
            entries[-1]['issue'] = 'KEL-246'
        if entries[-1]['id'] in ('gateway.http.post.f75abcd655a6d414', 'gateway.http.get.bd8aa576a35f14f7'):
            entries[-1]['issue'] = 'KEL-254'
        if method == 'GET' and route in (
            '/api/v1/billing/transactions', '/api/v1/billing/transactions/:id',
            '/api/v1/billing/transactions/summary', '/api/v1/billing/transactions/export',
            '/api/v1/billing/wallet', '/api/v1/billing/ledger',
        ):
            entries[-1]['issue'] = 'KEL-256'
        if method == 'GET' and route in (
            '/api/v1/billing/bank-accounts', '/api/v1/billing/vouchers',
            '/api/v1/billing/vouchers/:id', '/api/v1/billing/withdrawals',
            '/api/v1/billing/withdrawals/:id', '/api/v1/platform/withdrawals',
        ):
            entries[-1]['issue'] = 'KEL-261'
        if route in (
            '/api/v1/auth/register', '/api/v1/auth/login', '/api/v1/auth/memberships',
            '/api/v1/auth/tenant', '/api/v1/auth/password-reset/request',
            '/api/v1/auth/password-reset/confirm', '/api/v1/platform/auth/login',
            '/api/v1/platform/auth/challenge', '/api/v1/platform/auth/verify',
            '/api/v1/platform/me',
        ):
            entries[-1]['issue'] = 'KEL-252'
        if downstream == 'identity' and route.startswith((
            '/api/v1/tenants/', '/api/v1/tenant/', '/api/v1/invitations',
            '/api/v1/members', '/api/v1/tutors', '/api/v1/permissions', '/api/v1/roles',
        )):
            entries[-1]['issue'] = 'KEL-255'
        if downstream == 'identity' and route == '/api/v1/creator-requests':
            entries[-1]['issue'] = 'KEL-279'
        if route == '/api/v1/billing/webhooks/duitku':
            entries[-1]['issue'] = 'KEL-265'
        if downstream == 'identity' and route.startswith((
            '/api/v1/platform/configurations', '/api/v1/platform/registration-policy',
            '/api/v1/platform/catalog-policy', '/api/v1/platform/fee-policy',
            '/api/v1/platform/creator-requests',
        )):
            entries[-1]['issue'] = 'KEL-257'
        if downstream == 'billing' and method in ('POST', 'PATCH', 'DELETE') and route.startswith((
            '/api/v1/billing/bank-accounts', '/api/v1/billing/withdrawals',
            '/api/v1/billing/vouchers', '/api/v1/billing/transactions/:id/refund',
            '/api/v1/platform/withdrawals/',
        )):
            entries[-1]['issue'] = 'KEL-266'
        if route in LOCAL:
            rust_source, io, state = LOCAL[route]
            entries[-1].update(rustSource=rust_source, state=state)
            if io is not None:
                entries[-1]['io'] = io
    config_path = 'internal/config/config.go'
    config = git('show', sha + ':' + config_path)
    keys = sorted(set(re.findall(r'mapstructure:"([A-Z0-9_]+)"', config)))
    fixture = Path(__file__).resolve().parent / 'operators'
    descriptor = (fixture / 'identity.rpc.json').read_bytes()
    pins = json.loads((fixture / 'pins.json').read_text())
    if hashlib.sha256(descriptor).hexdigest() != pins['KEL-278']['descriptorSha256']:
        raise ValueError('Identity RPC descriptor pin mismatch')
    rpc = json.loads(descriptor)
    if rpc['goSha'] != pins['KEL-278']['go']:
        raise ValueError('Identity Go revision mismatch')
    billing_reads = {
        'transactions': 'transactions', 'detail': 'transactions/:id',
        'summary': 'transactions/summary', 'export': 'transactions/export',
        'wallet': 'wallet', 'ledger': 'ledger', 'accounts': 'bank-accounts',
        'vouchers': 'vouchers', 'vouchers-detail': 'vouchers/:id',
        'withdrawals': 'withdrawals', 'withdrawals-detail': 'withdrawals/:id',
        'platform': '/api/v1/platform/withdrawals',
    }
    read_ids = {row['path']: row['id'] for row in entries
                if row['owner'] == 'billing-rust' and row['method'] == 'GET'}
    gate = {key: read_ids[path if path.startswith('/') else '/api/v1/billing/' + path]
            for key, path in billing_reads.items()}
    if set(gate.values()) != set(read_ids.values()):
        raise ValueError('unassigned Billing GET')
    for key in ('reconciliations', 'subscription-lifecycle'):
        gate[key] = 'billing.internal.' + key
    return {'version': 'kel.contract-inventory/v1', 'goSha': sha,
            'identityGate': [row['id'] for row in entries if row['owner'] == 'identity-rust']
                            + ['identity.internal.session-check'],
            'billingReadGate': gate,
            'billingWorkerContracts': [
                {'id': 'billing.worker.' + name, 'kind': 'worker', 'issue': 'KEL-268',
                 'owner': 'billing-rust', 'service': 'billing', 'goSha': pins['KEL-261']['go'],
                 'evidence': 'internal/usecase/' + source + '.go'}
                for name, source in (
                    ('renewal', 'subscription_worker'), ('grace', 'subscription_worker'),
                    ('expiry', 'transaction_expiry_worker'), ('private-email', 'private_payment_email'),
                    ('reconciliation', 'reconciliation_worker'), ('lifecycle', 'reconciliation_worker'),
                    ('refund', 'reconciliation_worker'))],
            'contracts': entries,
            # KEL-248 owns cross-cutting middleware behavior, not routes; the
            # collector requires exactly these rows and no other fields.
            'middlewareContracts': [{'id': 'gateway.middleware.' + name, 'owner': 'api-gateway-rust',
                                     'issue': 'KEL-248'} for name in MIDDLEWARE],
            'proxyContracts': [{'id': 'gateway.proxy.' + name, 'owner': 'api-gateway-rust',
                                'issue': 'KEL-250'} for name in PROXY],
            'wsContracts': [{'id': 'gateway.ws.' + name, 'owner': 'api-gateway-rust',
                             'issue': 'KEL-251'} for name in WS],
            'cutoverContracts': [{'id': 'gateway.cutover.' + name, 'owner': 'api-gateway-rust',
                                  'issue': 'KEL-251'} for name in CUTOVER],
            # KEL-236 owns the cutover gate measurements, not routes.
            'integrationContracts': [{'id': 'gateway.integration.' + name, 'owner': 'api-gateway-rust',
                                      'issue': 'KEL-236'} for name in INTEGRATION],
            # KEL-239 proof IDs; route ownership and guards remain in the existing inventory.
            'academicIntegrationContracts': [
                {'id': 'academic.integration.rollback.catalog-public', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.rollback.class-config', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.rollback.operational', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.rollback.internal', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.isolated-read-profile', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.coverage-audit', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.performance-record', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.browser-smoke', 'issue': 'KEL-239', 'owner': 'academic-rust'},
                {'id': 'academic.integration.catalog-stale-snapshot', 'issue': 'KEL-239', 'owner': 'academic-rust'},
            ],
            # KEL-259 internal, credential-only Academic GETs measured directly against the service.
            'academicInternalContracts': [{'evidence': 'cmd/server/routes.go:118',
                                           'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                                           'guard': 'internal-credential',
                                           'id': 'academic.internal.private-request-chat.event',
                                           'issue': 'KEL-259',
                                           'method': 'GET',
                                           'owner': 'academic-rust',
                                           'path': '/internal/private-request-chat/events/:id',
                                           'service': 'academic'},
                                          {'evidence': 'cmd/server/routes.go:119',
                                           'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                                           'guard': 'internal-credential',
                                           'id': 'academic.internal.private-request-chat.deliveries',
                                           'issue': 'KEL-259',
                                           'method': 'GET',
                                           'owner': 'academic-rust',
                                           'path': '/internal/private-request-chat/deliveries',
                                           'service': 'academic'},
                                          {'evidence': 'cmd/server/routes.go:126',
                                           'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                                           'guard': 'internal-credential',
                                           'id': 'academic.internal.chat-context.schedule-request',
                                           'issue': 'KEL-259',
                                           'method': 'GET',
                                           'owner': 'academic-rust',
                                           'path': '/internal/chat-context/schedule-requests/:id',
                                           'service': 'academic'},
                                          {'evidence': 'cmd/server/routes.go:127',
                                           'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                                           'guard': 'internal-credential',
                                           'id': 'academic.internal.chat-context.report',
                                           'issue': 'KEL-259',
                                           'method': 'GET',
                                           'owner': 'academic-rust',
                                           'path': '/internal/chat-context/reports/:id',
                                           'service': 'academic'}],
            # KEL-264 Academic routes served directly on :8085; the Gateway never proxies them.
            'academicDirectContracts': [{'evidence': 'cmd/server/attendance_report_routes.go:23',
                                         'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                                         'guard': 'jwt+tenant-direct',
                                         'id': 'academic.direct.attendance.bulk',
                                         'issue': 'KEL-264',
                                         'method': 'POST',
                                         'owner': 'academic-rust',
                                         'path': '/api/v1/attendance/bulk',
                                         'service': 'academic'},
                                        {'evidence': 'cmd/server/attendance_report_routes.go:22',
                                         'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                                         'guard': 'jwt+tenant-direct',
                                         'id': 'academic.direct.attendance.by-session',
                                         'issue': 'KEL-264',
                                         'method': 'POST',
                                         'owner': 'academic-rust',
                                         'path': '/api/v1/attendance/by-session',
                                         'service': 'academic'}],
            # KEL-263 credential-only lifecycle writes; never mounted by the Gateway.
            'academicInternalWriteContracts': [
                {'evidence': 'cmd/server/routes.go:121',
                 'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'guard': 'internal-credential', 'id': 'academic.internal.enrollment.activate',
                 'issue': 'KEL-263', 'method': 'PUT', 'owner': 'academic-rust',
                 'path': '/internal/enrollments/:id/activate', 'service': 'academic'},
                {'evidence': 'cmd/server/routes.go:125',
                 'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'guard': 'internal-credential', 'id': 'academic.internal.enrollment.end',
                 'issue': 'KEL-263', 'method': 'PUT', 'owner': 'academic-rust',
                 'path': '/internal/enrollments/:id/end', 'service': 'academic'},
                {'evidence': 'cmd/server/routes.go:122',
                 'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'guard': 'internal-credential', 'id': 'academic.internal.enrollment.release',
                 'issue': 'KEL-263', 'method': 'PUT', 'owner': 'academic-rust',
                 'path': '/internal/enrollments/:id/release', 'service': 'academic'},
                {'evidence': 'cmd/server/routes.go:124',
                 'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'guard': 'internal-credential', 'id': 'academic.internal.enrollment.resume',
                 'issue': 'KEL-263', 'method': 'PUT', 'owner': 'academic-rust',
                 'path': '/internal/enrollments/:id/resume', 'service': 'academic'},
                {'evidence': 'cmd/server/routes.go:123',
                 'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'guard': 'internal-credential', 'id': 'academic.internal.enrollment.suspend',
                 'issue': 'KEL-263', 'method': 'PUT', 'owner': 'academic-rust',
                 'path': '/internal/enrollments/:id/suspend', 'service': 'academic'}],
            # KEL-267 workers and direct credential-only requeue, not Gateway routes.
            'academicWorkerContracts': [
                {'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'issue': 'KEL-267', 'owner': 'academic-rust', 'service': 'academic',
                 'id': 'academic.internal.private-request-chat.requeue', 'kind': 'internal',
                 'method': 'POST', 'path': '/internal/private-request-chat/deliveries/:id/requeue',
                 'guard': 'internal-credential', 'evidence': 'cmd/server/routes.go:120'},
                {'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'issue': 'KEL-267', 'owner': 'academic-rust', 'service': 'academic',
                 'id': 'academic.worker.parent-notification', 'kind': 'worker',
                 'evidence': 'internal/usecase/parent_notification_worker.go'},
                {'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'issue': 'KEL-267', 'owner': 'academic-rust', 'service': 'academic',
                 'id': 'academic.worker.private-request-chat', 'kind': 'worker',
                 'evidence': 'internal/usecase/private_chat.go'},
                {'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'issue': 'KEL-267', 'owner': 'academic-rust', 'service': 'academic',
                 'id': 'academic.worker.session-generation', 'kind': 'worker',
                 'evidence': 'internal/usecase/session_generation_worker.go'},
                {'goSha': 'b5b197a062971e165b73ff9163ca4483514251ac',
                 'issue': 'KEL-267', 'owner': 'academic-rust', 'service': 'academic',
                 'id': 'academic.worker.session-reminder', 'kind': 'worker',
                 'evidence': 'internal/usecase/session_reminder_worker.go'},
            ],
            # KEL-253 credential-only Chat writes, served directly by Chat and never mounted here.
            'chatInternalContracts': [
                {'evidence': 'cmd/server/main.go:115',
                 'goSha': '2ddc1be448accd14353ec82a534e4eab6d2faa03',
                 'guard': 'internal-credential', 'id': 'chat.internal.notifications',
                 'issue': 'KEL-253', 'method': 'POST', 'owner': 'chat-rust',
                 'path': '/internal/notifications', 'service': 'chat'},
                {'evidence': 'cmd/server/main.go:117',
                 'goSha': '2ddc1be448accd14353ec82a534e4eab6d2faa03',
                 'guard': 'internal-credential', 'id': 'chat.internal.private-request-events',
                 'issue': 'KEL-253', 'method': 'POST', 'owner': 'chat-rust',
                 'path': '/internal/private-request-events', 'service': 'chat'},
                {'evidence': 'cmd/server/main.go:116',
                 'goSha': '2ddc1be448accd14353ec82a534e4eab6d2faa03',
                 'guard': 'internal-credential', 'id': 'chat.internal.schedule-request-payment-links',
                 'issue': 'KEL-253', 'method': 'POST', 'owner': 'chat-rust',
                 'path': '/internal/schedule-request-payment-links', 'service': 'chat'},
            ],
            'identityIntegrationContracts': [
                {'id': 'identity.integration.' + name, 'issue': 'KEL-238',
                 'goSha': rpc['goSha'], 'owner': 'identity-rust', 'evidence': path}
                for name, path in (
                    ('migrations', 'cmd/migrate/main.go'), ('seed', 'cmd/seed/main.go'),
                    ('platform-admin', 'cmd/platform-admin/main.go'),
                    ('callers', 'ops/local/identity/clients.py'))],
            'identityRuntimeContracts': [
                {'id': 'identity.runtime.' + name, 'owner': 'identity-rust',
                 'goSha': 'b38991a1c95295262061973f97867901958c135c',
                 'issue': 'KEL-243', 'evidence': source}
                for name, source in (
                    ('health', 'cmd/server/health.go'), ('ready', 'cmd/server/readiness.go'),
                    ('grpc', 'cmd/server/main.go:226'), ('listeners', 'cmd/server/main.go:214'),
                    ('timeouts', 'cmd/server/lifecycle.go'), ('drain', 'cmd/server/lifecycle.go'),
                    ('config', 'internal/config/config.go'), ('pool', 'pkg/database/db.go'),
                    ('logging', 'internal/delivery/http/middleware/request_log.go'),
                    ('descriptor', 'pkg/proto/tenant/tenant.pb.go'),
                )
            ],
            'grpcContracts': [
                dict(method, id='gateway.grpc.' + method['path'].split('/')[-1] + '.' +
                     hashlib.sha256(method['path'].encode()).hexdigest()[:16],
                     owner=rpc['owner'], issue='KEL-278', goSha=rpc['goSha'],
                     evidence='ops/local/operators/identity.rpc.json')
                for method in rpc['methods']
            ],
            'billingInternalContracts': [
                {'id': 'billing.internal.' + name, 'path': '/internal/billing/' + path,
                 'method': verb, 'owner': 'billing-rust', 'issue': 'KEL-261',
                 'goSha': pins['KEL-261']['go'], 'guard': 'internal-credential',
                 'evidence': 'cmd/server/routes.go', 'service': 'billing',
                 'coverage': 'go-rust'}
                for name, path, verb in (
                    ('reconciliations', 'reconciliations', 'GET'),
                    ('subscription-lifecycle', 'subscription-lifecycle', 'GET'),
                )
            ],
            'identityInternalContracts': [
                {'id': 'identity.internal.session-check', 'method': 'GET',
                 'path': '/api/v1/internal/session/check', 'owner': 'identity-rust',
                 'issue': 'KEL-252', 'guard': 'bearer', 'service': 'identity',
                 'goSha': rpc['goSha'], 'evidence': 'cmd/server/main.go:150'},
            ],
            'billingInvoiceContracts': [
                {'id': 'billing.internal.' + name, 'path': '/internal/billing/' + path,
                 'method': 'POST', 'owner': 'billing-rust', 'issue': 'KEL-260',
                 'guard': 'internal-credential', 'service': 'billing',
                 'goSha': pins['KEL-261']['go'], 'evidence': 'cmd/server/routes.go',
                 'priorGoCapture': 'KEL-261' if name in ('voucher-preview','private-request-invoice') else None}
                for name, path in (
                    ('transactions', 'transactions'), ('transactions.cancel', 'transactions/cancel'),
                    ('voucher-preview', 'vouchers/preview'), ('private-request-invoice', 'private-request-invoice'),
                )
            ],
            'billingCallbackContracts': [
                {'id': 'billing.internal.reconciliations.requeue', 'method': 'POST',
                 'path': '/internal/billing/reconciliations/requeue', 'owner': 'billing-rust',
                 'issue': 'KEL-265', 'guard': 'internal-credential', 'service': 'billing',
                 'goSha': pins['KEL-261']['go'], 'evidence': 'cmd/server/routes.go:115'},
            ],
            'chatIntegrationContracts': [
                {'id': 'chat.integration.' + name, 'owner': 'chat-rust', 'issue': 'KEL-237'}
                for name in ('switch-go-rust-go', 'inflight-response-lost', 'membership-revoke-queued',
                             'ticket-stale-across-switch', 'web-reconnect-cross-runtime', 'coverage-audit')
            ],
            'configuration': {'source': config_path, 'keys': keys},
            'runtime': {'source': 'cmd/server/main.go', 'workers': [], 'migrations': [],
                        'cli': ['server'], 'dependencies': ['identity', 'academic', 'billing', 'chat', 'redis'],
                        'note': 'Gateway owns no SQL migrations or background business workers; downstream contracts remain leaf-owned.'}}


def rust_routes(inventory):
    guards = {'public': 'Public', 'jwt+session': 'Session',
              'jwt+session+platform': 'Platform', 'jwt+session+tenant': 'Tenant'}
    lines = ['// Generated by ops/local/inventory.py --rust-routes from the pinned Go router.',
             'use super::{Guard::*, Upstream::*};', '', '#[rustfmt::skip]',
             'pub(super) const ROUTES: &[super::Route] = &[']
    # Static routes take precedence over patterns in each method's tree.
    for row in sorted(inventory['contracts'], key=lambda r: ':' in r['path']):
        path = row['path'].removeprefix('/api/v1/')
        if path == row['path']:
            continue
        upstream = ('ChatSocket' if (row['method'], path) == ('GET', 'chat/ws')
                    else row['owner'].removesuffix('-rust').title())
        guard = guards[row['guard']]
        lines.append(f'    ("{row["method"]}", b"{path}", {guard}, {upstream}),')
    return '\n'.join(lines + ['];'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', type=Path)
    parser.add_argument('revision')
    parser.add_argument('--rust-routes', action='store_true')
    args = parser.parse_args()
    inventory = generate(args.repo, args.revision)
    print(rust_routes(inventory) if args.rust_routes else json.dumps(inventory, indent=2, sort_keys=True))
