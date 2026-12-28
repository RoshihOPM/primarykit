# HTTP Integrations — explicitly trusted outbound HTTPS

The optional `http_integrations` module is a synchronous adapter for
third-party provider calls. No public HTTP route, Django migration, Redis,
RabbitMQ or third-party Python dependency is installed.

Configure the transport **in server-owned code** with a hard-coded allowlist
of exact hostnames, and construct requests only with provider-relative paths:

```python
from apps.http_integrations.services import ProviderClient

provider = ProviderClient(
    base_url="https://api.example-provider.com/v1",
    allowed_hosts=("api.example-provider.com",),
    timeout=5.0,
    retries=2,
)
result = provider.request("GET", "/vehicles")
```

Host restrictions: HTTPS only, port 443, no URL credentials, fragment or query
in base origin, no localhost/local/internal hostnames or IP literals. The client
disables environment proxy handling, does **not follow redirects** and cannot
be given an absolute request URL. Request paths are rejected with `ValueError`
when they contain `.`/`..` segments in plain or percent-encoded form (`%2e%2e`,
`%2f`), backslashes (`\` or `%5c`), raw spaces or control characters. The check
is repeated on every decoding round, so double encoding (`%252e%252e`) is
refused too, as is a path still changing after three rounds. A `;params` suffix
is ignored when a segment is compared (`/a/..;/admin`, `/a/..;x=1/admin`),
percent-encoded bytes must be valid UTF-8 (overlong `%c0%ae` is refused) and the
path with its query must be ASCII: percent-encode non-ASCII characters yourself.
Ordinary segments with parameters (`/items/a;v=1`), `%20` and query strings are
accepted. Path and response are bounded. Retries use
bounded exponential backoff on transport errors / 429 / 502 / 503 / 504, and
are limited to GET/HEAD/OPTIONS unless an explicit idempotency key is supplied.
POST/PUT/PATCH/DELETE without that key are never retried. Do not assume that
a remote provider implements an idempotency-key contract; verify with its API
docs before enabling retries for its non-safe methods.

Transport errors are every `OSError` (DNS/connect failures, timeouts, resets,
`ssl.SSLError` during a read) and `http.client.HTTPException`, whether they occur
while connecting or while reading a success **or error-status** body. They
follow the retry rules above and finally surface as `ProviderTransportError`.
Bodies of 4xx/5xx responses are read with the same size limit and returned as a
`ProviderResponse`.

`timeout` applies to every socket operation and is also a **total budget for
reading the body of one attempt**: the body is read in chunks and abandoned once
`timeout` seconds have passed since the attempt started. Behaviour change: a
slow but steady response that used to succeed because every single read stayed
under `timeout` now fails with `ProviderTransportError` when the whole body
takes longer than `timeout`; raise `timeout` (maximum 30 s) for such providers.

This is not a hard wall-clock guarantee. The deadline covers **body reads
only**. Connecting, the TLS handshake, the status line, the response headers
and the chunk-size lines of a chunked body are read by the standard library and
are bounded only per socket operation, so a provider that trickles those bytes
one at a time is not cut off by the deadline. The deadline is also checked
between socket reads, so an attempt can overrun by up to one more `timeout`.
Every retry gets a fresh deadline, and backoff sleeps (at most 1 s each) come on
top. Run calls that need a strict budget in a worker with its own time limit.

Security notes: DNS rebinding and private-IP DNS resolution require **network
egress restrictions and controlled provider DNS** at deployment; a hostname
allowlist alone does not supply complete SSRF protection. Provider credentials
should come from a trusted secrets manager, not client input. Never log URL
queries, credentials, payloads, response bodies or raw transport exceptions.
`ProviderTransportError` deliberately returns a generic message, and
`repr(ProviderResponse)` shows only the status, never the body.

This is a small synchronous foundation. Client services own retry budgets,
remote provider data validation, distributed circuit breaking, metrics,
monitoring and sandbox integration tests. It is not a payment gateway and
does not guarantee exactly-once delivery.
