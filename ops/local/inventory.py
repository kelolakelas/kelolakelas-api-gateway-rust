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
    config_path = 'internal/config/config.go'
    config = git('show', sha + ':' + config_path)
    keys = sorted(set(re.findall(r'mapstructure:"([A-Z0-9_]+)"', config)))
    return {'version': 'kel.contract-inventory/v1', 'goSha': sha,
            'contracts': entries,
            # KEL-248 owns cross-cutting middleware behavior, not routes; the
            # collector requires exactly these rows and no other fields.
            'middlewareContracts': [{'id': 'gateway.middleware.' + name, 'owner': 'api-gateway-rust',
                                     'issue': 'KEL-248'} for name in MIDDLEWARE],
            'proxyContracts': [{'id': 'gateway.proxy.' + name, 'owner': 'api-gateway-rust',
                                'issue': 'KEL-250'} for name in PROXY],
            'configuration': {'source': config_path, 'keys': keys},
            'runtime': {'source': 'cmd/server/main.go', 'workers': [], 'migrations': [],
                        'cli': ['server'], 'dependencies': ['identity', 'academic', 'billing', 'chat', 'redis'],
                        'note': 'Gateway owns no SQL migrations or background business workers; downstream contracts remain leaf-owned.'}}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', type=Path)
    parser.add_argument('revision')
    args = parser.parse_args()
    print(json.dumps(generate(args.repo, args.revision), indent=2, sort_keys=True))
