"""Fail-closed network-locality classification (S01, Sol design-review amendment 4).

This module is the **single** locality classifier. Both containment enforcement
(``providers.contained.ContainedProvider``) and the GUI's egress language
(``gui/app.py``) must call it, so the label the user reads and the rule the
transport enforces can never disagree.

Locality is decided from the provider's ``base_url`` alone. Authentication
requirements are *not* evidence of locality: an OpenAI-compatible server at a
public HTTPS URL may set ``requires_api_key: false``, and Sol's P1 #5 finding on
PR #14 was exactly that confusion.

The classifier is fail-closed. A URL counts as local **only** when it provably
addresses this machine's loopback interface. Everything else — missing,
malformed, non-HTTP(S), credential-bearing, or naming a host that is not a
verified loopback address — is remote.

Note that a loopback-looking URL is not on its own sufficient: an SDK that
follows redirects or honours ``HTTP_PROXY`` can still egress from a ``127.0.0.1``
base URL. ``providers.contained.build_hardened_http_client`` closes that hole;
this module only answers the addressing question.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

# Only these literal names are honoured without an IP parse. "localhost" is
# conventionally pinned to loopback in /etc/hosts; no other name is trusted,
# because DNS resolution is attacker-influenceable and is not re-checked at
# connection time.
_LOCALHOST_NAMES = frozenset({"localhost"})

# Non-HTTP(S) schemes (file:, ftp:, gopher:, unix:, ...) are refused rather than
# reasoned about. S01 contains HTTP provider transports; anything else is remote.
_ALLOWED_SCHEMES = frozenset({"http", "https"})


def is_loopback_url(base_url: object) -> bool:
    """Return ``True`` only for a URL provably addressing the loopback interface.

    Fail-closed on every ambiguity. Rejects:

    - ``None``, non-``str``, empty, or whitespace-only values;
    - URLs that do not parse, or whose port is malformed (``http://127.0.0.1:notaport``);
    - schemes other than ``http``/``https``;
    - credentials in the authority (``http://127.0.0.1@evil.example``), which are a
      classic host-confusion vector;
    - any hostname that is neither exactly ``localhost`` nor an IP literal whose
      ``ipaddress`` object reports ``is_loopback`` (covers 127.0.0.0/8 and ``::1``).

    IPv4-mapped IPv6 (``::ffff:127.0.0.1``) is **explicitly rejected** rather than
    delegated to ``ipaddress``. CPython's ``IPv6Address.is_loopback`` changed to
    follow ``ipv4_mapped`` in recent 3.12 patch releases, so delegating would make
    a security classifier's verdict depend on the interpreter patch version — it
    returns ``False`` on 3.10 and ``True`` on 3.12.13. Pinning it here keeps the
    rule deterministic, and fail-closed is the right side to err on: SDK and proxy
    handling of mapped addresses is inconsistent, so a mapped literal is not
    reliable evidence of where the bytes actually go.
    """
    if not isinstance(base_url, str):
        return False
    raw = base_url.strip()
    if not raw:
        return False

    try:
        parts = urlsplit(raw)
    except ValueError:
        return False

    if parts.scheme.lower() not in _ALLOWED_SCHEMES:
        return False

    # ``username``/``password`` are parsed from the authority. Their presence means
    # the human-visible host may not be the connected host.
    try:
        if parts.username is not None or parts.password is not None:
            return False
        # Accessing ``port`` validates it; a malformed port raises ValueError.
        _ = parts.port
        hostname = parts.hostname
    except ValueError:
        return False

    if not hostname:
        return False

    # urlsplit lowercases nothing for us on some inputs; a trailing root dot
    # ("localhost.") is the same name to a resolver, so normalise both.
    host = hostname.strip().lower().rstrip(".")
    if not host:
        return False

    if host in _LOCALHOST_NAMES:
        return True

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # Not an IP literal and not an allow-listed name -> a DNS name we cannot
        # verify. Remote.
        return False

    # Version-independent rejection of IPv4-mapped IPv6 (see docstring).
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return False
    return address.is_loopback


def provider_is_local(provider_cfg: object) -> bool:
    """Return ``True`` when a ``ProviderConfig`` addresses a loopback endpoint.

    A provider with no ``base_url`` uses its SDK's public default endpoint
    (``api.anthropic.com``, ``api.openai.com``) and is therefore remote.
    """
    return is_loopback_url(getattr(provider_cfg, "base_url", None))


def model_is_local(config: object, model_id: str) -> bool:
    """Return ``True`` when ``model_id`` resolves to a loopback-addressed provider.

    Fail-closed: an unknown model id, or a model naming a provider absent from
    config, is remote. Used by the GUI to compute egress language for every task
    chain, and by the architecture tests.
    """
    models = getattr(config, "models", {}) or {}
    providers = getattr(config, "providers", {}) or {}
    model = models.get(model_id)
    if model is None:
        return False
    provider = providers.get(getattr(model, "provider", ""))
    if provider is None:
        return False
    return provider_is_local(provider)
