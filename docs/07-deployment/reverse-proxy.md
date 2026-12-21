# Reverse proxy

Status: draft v0.1 (2026-12-21).

Requirements: FR-5, FR-9, SEC-1, SEC-4, SEC-5, OPS-1, OPS-3. Decisions: D-39, D-56, D-64, D-69. Architecture inputs: `../01-architecture/overview.md` 7.3 to 7.5, `multi-user-and-security.md` 3, 4, 6, 10 (T10, T20).

The service sits on a subdomain behind the user's existing reverse proxy (D-56). We do not know which proxy that is, so this doc gives nginx, Caddy and Traefik variants and a startup self-test that tells the operator when streaming is broken (D-64).

## 1. Requirements for any proxy

| # | Requirement | Why | Value |
|---|---|---|---|
| P1 | TLS with a public certificate on `research.example.com` | OS notifications and service workers need a secure context (FR-9); bearer tokens (SEC-1) | Let's Encrypt via the existing proxy |
| P2 | HTTP/2 to browsers | HTTP/1.1 allows only 6 SSE connections per browser and domain across all tabs (`overview.md` 7.4) | `h2` on 443 |
| P3 | No response buffering on stream paths | Buffered SSE freezes the live view (FR-5, `pitfalls.md` 8.4) | `/v1/stream`, `/v1/runs/*/events`, `/v1/_selftest/stream` |
| P4 | No compression on stream paths | Compressors can hold bytes until a block fills | Exclude `text/event-stream` |
| P5 | Idle read timeout above the 15 s keep-alive, stream lifetime of at least 10 min | Server closes streams at access-token expiry (10 min, D-69) | Read timeout 300 s |
| P6 | Max request body small | Questions are at most 2,000 characters (SEC-2) | 256 KB at the proxy; the app enforces 64 KB |
| P7 | Real client IP forwarded, client-supplied `X-Forwarded-For` not trusted blindly | Per-IP limits on register and login (SEC-5) | Proxy sets `X-Forwarded-For`; app trusts it only from the proxy address (`FORWARDED_ALLOW_IPS`) |
| P8 | Upstream keep-alive shorter than the app's | Avoids 502s when the app closes an idle upstream connection the proxy is about to reuse | uvicorn `--timeout-keep-alive 75`; proxy upstream idle 60 s |
| P9 | Langfuse is not on the public subdomain | Traces hold all questions and passages (T20) | SSH tunnel (Decisions needed 2) |

The app itself sends `Content-Type: text/event-stream`, `Cache-Control: no-cache` and `X-Accel-Buffering: no` on stream responses, plus a comment line every 15 s (`overview.md` 7.5).

## 2. nginx (host-installed)

nginx buffers proxied responses by default (`proxy_buffering on`); buffering "can also be enabled or disabled by passing yes or no in the X-Accel-Buffering response header field" ([nginx proxy module](https://nginx.org/en/docs/http/ngx_http_proxy_module.html), fetched 2026-12-21). The app sends that header, but the explicit location block below does not depend on it. `proxy_read_timeout` (default 60 s) applies "only between two successive read operations", so keep-alive comments keep a stream open (same source).

```nginx
# /etc/nginx/sites-available/research.example.com
upstream wikiwoowoo_api {
    server 127.0.0.1:8080;
    keepalive 16;
    keepalive_timeout 60s;              # below uvicorn --timeout-keep-alive 75 (P8)
}

server {
    listen 80;
    listen [::]:80;
    server_name research.example.com;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;                            # nginx >= 1.25.1; older: "listen 443 ssl http2;"
    server_name research.example.com;

    ssl_certificate     /etc/letsencrypt/live/research.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/research.example.com/privkey.pem;

    client_max_body_size 256k;           # P6

    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host              $host;
    proxy_set_header X-Real-IP         $remote_addr;
    proxy_set_header X-Forwarded-For   $remote_addr;     # overwrite, do not append client value (P7)
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_connect_timeout 5s;
    proxy_send_timeout    60s;
    proxy_read_timeout    60s;

    # Streams: no buffering, no gzip, long read timeout (P3, P4, P5)
    location ~ ^/v1/(stream|runs/[^/]+/events|_selftest/stream)$ {
        proxy_pass http://wikiwoowoo_api;
        proxy_buffering off;
        proxy_cache off;
        gzip off;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    location / {
        proxy_pass http://wikiwoowoo_api;
    }
}
```

If the existing nginx config already sets `gzip_types` with `text/event-stream`, or a global `proxy_buffering on` with `proxy_ignore_headers X-Accel-Buffering`, the location block above still wins for stream paths.

**Behind Cloudflare or another CDN:** replace `$remote_addr` with the real-IP module (`set_real_ip_from <CDN ranges>; real_ip_header CF-Connecting-IP;`) so `$remote_addr` becomes the visitor's address.

**TLS:** `certbot --nginx -d research.example.com` (or `certbot certonly --webroot -w /var/www/certbot ...`). Certbot installs a renewal timer; check with `systemctl list-timers | grep certbot`. If the parent site already has a wildcard certificate for `*.example.com` (usually DNS-01), reuse it.

## 3. Caddy

Caddy flushes immediately when the response has `Content-Type: text/event-stream`, and then `flush_interval` has no effect ([Caddy reverse_proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy), fetched 2026-12-21). By default it ignores client-sent `X-Forwarded-*` values "to prevent spoofing" and sets its own (same source). TLS is automatic.

```caddyfile
research.example.com {
    request_body {
        max_size 256KB
    }

    # Compress everything except event streams (P4)
    @compressible not path /v1/stream /v1/runs/*/events /v1/_selftest/stream
    encode @compressible zstd gzip

    reverse_proxy 127.0.0.1:8080 {      # or api:8080 if Caddy runs in Docker on the proxy network
        flush_interval -1                # belt and braces; SSE already flushes immediately
        transport http {
            keepalive 60s                # P8
            dial_timeout 5s
        }
    }
}
```

If Caddy sits behind a CDN, add the global option `servers { trusted_proxies static <CDN ranges> }` and `client_ip_headers CF-Connecting-IP` (re-check the global options page at install).

## 4. Traefik v3

Traefik's entry point defaults are `readTimeout` 60 s, `writeTimeout` 0 s and `idleTimeout` 180 s ([Traefik entry points](https://doc.traefik.io/traefik/routing/entrypoints/), fetched 2026-12-21). `readTimeout` covers reading the request, which is tiny for our stream GETs, and `writeTimeout` 0 means no cap on a long stream response, so the defaults work. Traefik does not buffer responses unless the `buffering` middleware is attached; never attach it to this router. Go's reverse proxy, which Traefik builds on, flushes `text/event-stream` responses immediately (re-check at install). If a `compress` middleware is shared across routers, confirm `text/event-stream` is in its excluded content types (re-check at install: <https://doc.traefik.io/traefik/middlewares/http/compress/>).

Labels on the `api` service when Traefik runs in Docker with the Docker provider (api joins the external `proxy` network and drops its published port):

```yaml
services:
  api:
    networks: [wk_app, proxy]
    labels:
      - traefik.enable=true
      - traefik.docker.network=proxy
      - traefik.http.routers.wk.rule=Host(`research.example.com`)
      - traefik.http.routers.wk.entrypoints=websecure
      - traefik.http.routers.wk.tls.certresolver=letsencrypt   # name of the existing resolver
      - traefik.http.services.wk.loadbalancer.server.port=8080
      - traefik.http.services.wk.loadbalancer.healthcheck.path=/readyz
      - traefik.http.services.wk.loadbalancer.healthcheck.interval=10s
networks:
  proxy:
    external: true
```

No request-body limit at the Traefik layer: Traefik's only body limit lives in the `buffering` middleware, which can also buffer responses and would break streaming (re-check at install: <https://doc.traefik.io/traefik/middlewares/http/buffering/>). The app's 64 KB limit (P6) covers it.

Static config items to confirm on the existing Traefik: an HTTPS entry point with HTTP/2 (on by default), a Let's Encrypt `certificatesResolvers` entry, and `entryPoints.websecure.forwardedHeaders.trustedIPs` set only if a CDN sits in front.

With the Docker provider, Traefik load-balances across every healthy container of the service, so the zero-downtime option (`compose-and-config.md` 7.1) needs no proxy change: scale to two, then roll.

## 5. Real client IP chain

| Proxy placement | Address the app sees | `FORWARDED_ALLOW_IPS` |
|---|---|---|
| Host nginx or Caddy to `127.0.0.1:8080` | The `wk_app` bridge gateway (`172.30.0.1`), because Docker's port publishing forwards from the gateway | `172.30.0.1` |
| Traefik or Caddy container on the `proxy` network | The proxy container's IP on `proxy` | The `proxy` network subnet |
| CDN in front of the proxy | Handled at the proxy (real-IP module or `trusted_proxies`) | As above |

uvicorn runs with `--proxy-headers --forwarded-allow-ips=$FORWARDED_ALLOW_IPS`. The self-test (section 8) checks the result.

## 6. Two api replicas (later)

For the zero-downtime option, nginx uses `server 127.0.0.1:8081 max_fails=1 fail_timeout=5s; server 127.0.0.1:8082 ...;` in the upstream; Caddy lists both with `lb_policy round_robin` and `health_uri /readyz`; Traefik needs nothing (section 4). nginx retries only idempotent requests on failure by default, which is what we want; `POST /v1/runs` is idempotent through `request_id` anyway.

## 7. Security headers and CSP

Set by the app on every response (Decisions needed 1), so they are identical behind any proxy and covered by tests:

| Header | Value | Note |
|---|---|---|
| `Strict-Transport-Security` | `max-age=31536000` | Add `includeSubDomains` only if the parent site's policy allows it |
| `Content-Security-Policy` | see below | T10 |
| `X-Content-Type-Options` | `nosniff` | |
| `Referrer-Policy` | `strict-origin-when-cross-origin`; `no-referrer` on `/verify` and `/reset` pages | Tokens in those URLs (`multi-user-and-security.md` 2.1) |
| `Permissions-Policy` | `camera=(), microphone=(), geolocation=(), payment=(), usb=()` | Notifications are not governed by this header |
| `Cross-Origin-Opener-Policy` | `same-origin` | |
| `Cross-Origin-Resource-Policy` | `same-origin` | |
| `Cache-Control` | `no-store` on `/v1/*`; `public, max-age=31536000, immutable` on hashed `/assets/*`; `no-cache` on `index.html` | Deploys take effect on next load |

CSP for the SPA (same origin for API and assets, no third-party scripts, no images from Wikipedia):

```text
default-src 'self';
script-src 'self';
style-src 'self';
img-src 'self' data:;
font-src 'self';
connect-src 'self';
worker-src 'self';
manifest-src 'self';
object-src 'none';
base-uri 'none';
frame-ancestors 'none';
form-action 'self';
upgrade-insecure-requests
```

Notes: links to `https://en.wikipedia.org/` are plain navigations and need no CSP entry. If the chosen UI kit injects `<style>` elements at runtime, add hashes or, as a last resort, `style-src 'self' 'unsafe-inline'` (styles cannot run script); `03-frontend/` must confirm. Start with `Content-Security-Policy-Report-Only` for the first deploy to staging, then enforce.

## 8. Startup stream self-test (D-64)

### 8.1 What it checks

| Check | Pass condition | Failure means |
|---|---|---|
| Reachability | `GET {PUBLIC_BASE_URL}/v1/_selftest/stream` returns 200 over HTTPS with a valid certificate | DNS, TLS or proxy route wrong |
| No buffering | Three events sent at t = 0 s, 2 s, 4 s arrive with gaps of at least 1.5 s; first byte within 1.5 s | Proxy or CDN buffers (P3) |
| No compression | No `Content-Encoding` on the response | P4 |
| Content type | `text/event-stream` intact | Proxy rewrites headers |
| HTTP/2 | Negotiated protocol is `h2` | P2: browsers hit the 6-connection limit |
| Client IP | The IP the app derived equals the VPS public IP (the test calls its own public URL, so it arrives from that address), not the bridge gateway | P7: per-IP limits would see one client |
| Long stream (CLI only, `--long`) | An 11-minute stream with only keep-alive comments ends with the server's final event, not a proxy cut | P5 |

### 8.2 How it runs

```mermaid
sequenceDiagram
  autonumber
  participant A as api (startup task)
  participant P as reverse proxy (public URL)
  participant E as api /v1/_selftest/stream
  participant DB as Postgres
  A->>A: wait 20 s after ready (proxy health checks settle)
  A->>P: GET /v1/_selftest/stream, header X-WK-Selftest HMAC(selftest_key, ts, nonce)
  P->>E: forward
  E->>E: verify HMAC (60 s window, single-use nonce)
  E-->>A: event 1 (t=0), event 2 (t=2 s), event 3 (t=4 s) with observed client IP and protocol
  A->>A: measure arrival gaps, headers, protocol, IP
  alt all pass
    A->>DB: service_flags.selftest_stream = {ok, at}
  else any fails
    A->>DB: service_flags.selftest_stream = {failed, checks, at}
    A->>A: log WARN with the failing check and a link to this doc
    Note over A,DB: alert evaluator raises stream_selftest_failed (observability-and-alerts.md)
  end
```

- Runs on every api start, daily from the maintenance leader, and on demand: `docker compose run --rm cli selftest stream [--long]`.
- It warns and alerts; it never blocks readiness (D-64). A failed reachability check while the proxy is still being configured is normal on first install.
- The endpoint rejects requests without a valid HMAC (404), so it is not a public open stream, and is rate-limited to 10 per minute.
- If the VPS cannot reach its own public IP (NAT hairpin is unusual on VPSs but possible), the test reports `unreachable_from_self` and suggests `selftest stream --resolve <proxy-ip>`; the operator then runs it from a laptop: `wikiwoowoo selftest stream --url https://research.example.com` with the key.

## Sources

Fetched 2026-12-21:

- nginx `ngx_http_proxy_module` (`proxy_buffering`, `X-Accel-Buffering`, `proxy_read_timeout`): <https://nginx.org/en/docs/http/ngx_http_proxy_module.html>
- Caddy `reverse_proxy` (immediate flush for `text/event-stream`, `trusted_proxies`): <https://caddyserver.com/docs/caddyfile/directives/reverse_proxy>
- Traefik entry points (timeouts, `forwardedHeaders.trustedIPs`): <https://doc.traefik.io/traefik/routing/entrypoints/>

Re-check at install:

- nginx `http2` directive: <https://nginx.org/en/docs/http/ngx_http_v2_module.html>
- nginx real IP module: <https://nginx.org/en/docs/http/ngx_http_realip_module.html>
- Traefik compress and buffering middlewares: <https://doc.traefik.io/traefik/middlewares/http/compress/>, <https://doc.traefik.io/traefik/middlewares/http/buffering/>
- Traefik Let's Encrypt resolvers: <https://doc.traefik.io/traefik/https/acme/>
- Caddy automatic HTTPS: <https://caddyserver.com/docs/automatic-https>
- Certbot: <https://certbot.eff.org/instructions>
- uvicorn proxy headers and keep-alive: <https://www.uvicorn.org/settings/>
- MDN CSP: <https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/CSP>
- WHATWG SSE keep-alive guidance: <https://html.spec.whatwg.org/multipage/server-sent-events.html>

## Open questions

1. Which proxy (nginx, Caddy, Traefik, Apache, other) and which version runs the existing site, and does it run on the host or in Docker? (Apache needs `flushpackets=on` on the `ProxyPass` for stream paths; snippet on request.)
2. How are certificates managed today: certbot per host, a wildcard via DNS-01, the proxy's built-in ACME, or a CDN?
3. Is the parent domain behind Cloudflare or another CDN? If so, is the subdomain proxied (orange cloud) or DNS-only? CDNs add their own idle timeouts and IP headers.
4. Does the parent site send HSTS with `includeSubDomains` already?

## Decisions needed

1. **Who sets security headers and CSP?**
   - (a) The app, on every response.
   - (b) The reverse proxy.
   - (c) Both (proxy for HSTS, app for the rest).
   - **Recommendation: (a).** Same headers behind any of the three proxies, versioned with the SPA that the CSP must match, and testable in CI. Remove duplicates if the proxy already adds some.

2. **How does the operator reach Langfuse?**
   - (a) SSH tunnel only (`ssh -L 3000:127.0.0.1:3000`), Langfuse published on loopback.
   - (b) An operator subdomain through the reverse proxy, with an IP allowlist plus Langfuse login.
   - (c) An operator subdomain with Langfuse login only.
   - **Recommendation: (a).** Traces contain every question and passage (T20); a tunnel exposes nothing new and costs one command. Choose (b) if non-SSH users need traces.
