"""Incident scenarios.

Each scenario is data: a fault, the telemetry that responds to it, the changes around it (some
guilty, some merely nearby) and what each possible action would really do. ``GroundTruth`` is used
by the evaluator and by nothing else; no tool exposes it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from firebreak.models import ActionKind, Alert, Change, ChangeKind

Effect = Literal["resolves", "temporary", "partial"]


@dataclass(frozen=True)
class Metric:
    service: str
    name: str
    unit: str
    base: float
    amplitude: float = 0.0  # added at full fault intensity
    noise: float = 0.03  # relative
    sawtooth: bool = False  # climbs and resets while the fault is active (e.g. OOM loops)
    drift: tuple[float, float] | None = None  # (start minute, relative change), unrelated to fault


@dataclass(frozen=True)
class LogPattern:
    service: str
    level: Literal["ERROR", "WARN", "INFO"]
    message: str
    per_min: float  # at full fault intensity
    background: bool = False  # present regardless of the fault


@dataclass(frozen=True)
class GroundTruth:
    change_id: str
    fix: tuple[ActionKind, str]
    red_herrings: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    blurb: str
    alert: Alert
    onset_min: float
    shape: Literal["step", "ramp"]
    ramp_min: float
    metrics: tuple[Metric, ...]
    logs: tuple[LogPattern, ...]
    changes: tuple[Change, ...]
    dependencies: dict[str, tuple[str, ...]]
    effects: dict[tuple[ActionKind, str], Effect]
    truth: GroundTruth
    sli: tuple[str, str] = field(default=("", ""))

    @property
    def services(self) -> set[str]:
        return {m.service for m in self.metrics}


def _change(
    id: str, kind: ChangeKind, service: str, at: float, title: str, author: str, detail: str
) -> Change:
    return Change(
        id=id, kind=kind, service=service, at_min=at, title=title, author=author, detail=detail
    )


D, F, J, C = ChangeKind.DEPLOY, ChangeKind.FLAG, ChangeKind.JOB, ChangeKind.CERTIFICATE
A = ActionKind


POOL = Scenario(
    id="checkout-latency",
    title="Checkout latency spike",
    blurb="p99 is up 13× during a marketing push. Is it the traffic, or something else?",
    alert=Alert(
        service="checkout",
        metric="p99_latency_ms",
        unit="ms",
        threshold=1500,
        value=4180,
        title="checkout p99 latency above 1,500 ms",
        description="p99 latency has breached the SLO. Customers report carts hanging at payment.",
    ),
    sli=("checkout", "p99_latency_ms"),
    onset_min=-13,
    shape="step",
    ramp_min=0,
    metrics=(
        Metric("checkout", "p99_latency_ms", "ms", 320, 3850, 0.05),
        Metric("checkout", "error_rate_pct", "%", 0.2, 6.4, 0.10),
        Metric("checkout", "requests_per_s", "rps", 850, 0, 0.02, drift=(-41, 0.14)),
        Metric("checkout", "cpu_pct", "%", 38, 0, 0.05),
        Metric("checkout", "db_pool_in_use_pct", "%", 44, 56, 0.02),
        Metric("postgres-orders", "query_p99_ms", "ms", 12, 0, 0.06),
        Metric("postgres-orders", "cpu_pct", "%", 41, 0, 0.05),
        Metric("payments", "p99_latency_ms", "ms", 210, 0, 0.05),
    ),
    logs=(
        LogPattern(
            "checkout",
            "ERROR",
            "HikariPool-1 - Connection is not available, request timed out after 30000ms",
            141,
        ),
        LogPattern("checkout", "WARN", "Slow request POST /checkout/confirm exceeded 3000ms", 96),
        LogPattern(
            "checkout",
            "INFO",
            "Applied promo code from holiday-banner campaign",
            22,
            background=True,
        ),
        LogPattern("payments", "INFO", "Charge captured", 310, background=True),
    ),
    changes=(
        _change(
            "dep-checkout-241",
            D,
            "checkout",
            -16,
            "checkout v2.41.0: bump DB client, tidy pool config",
            "m.okafor",
            "- db.pool.maximumPoolSize: 40\n+ db.pool.maximumPoolSize: 8\n- hikaricp 5.0.1\n+ hikaricp 6.2.0",
        ),
        _change(
            "flag-holiday-banner",
            F,
            "web",
            -42,
            "holiday-banner enabled for 100% of visitors",
            "growth-team",
            "holiday-banner: 10% -> 100%\ntype: static banner linking to /sale",
        ),
        _change(
            "dep-inventory-193",
            D,
            "inventory",
            -184,
            "inventory v1.9.3: add SKU validation",
            "s.lindqvist",
            "+ validate SKU checksum on write",
        ),
    ),
    dependencies={"checkout": ("postgres-orders", "payments", "inventory"), "web": ("checkout",)},
    effects={
        (A.ROLLBACK_DEPLOY, "dep-checkout-241"): "resolves",
        (A.SCALE_OUT, "checkout"): "partial",
        (A.RESTART_SERVICE, "checkout"): "temporary",
    },
    truth=GroundTruth(
        "dep-checkout-241", (A.ROLLBACK_DEPLOY, "dep-checkout-241"), ("flag-holiday-banner",)
    ),
)

LEAK = Scenario(
    id="recommendations-oom",
    title="Recommendations crash loop",
    blurb="Pods keep running out of memory. A restart looks like it helps. Does it?",
    alert=Alert(
        service="recommendations",
        metric="error_rate_pct",
        unit="%",
        threshold=5,
        value=17.6,
        title="recommendations error rate above 5%",
        description="Error rate is climbing and pods are restarting. Product pages load without suggestions.",
    ),
    sli=("recommendations", "error_rate_pct"),
    onset_min=-31,
    shape="ramp",
    ramp_min=12,
    metrics=(
        Metric("recommendations", "error_rate_pct", "%", 0.3, 17.5, 0.06),
        Metric("recommendations", "memory_pct", "%", 47, 51, 0.02, sawtooth=True),
        Metric("recommendations", "gc_pause_ms", "ms", 18, 640, 0.08),
        Metric("recommendations", "requests_per_s", "rps", 1240, 0, 0.02),
        Metric("recommendations", "cpu_pct", "%", 42, 31, 0.05),
        Metric("redis-cache", "hit_rate_pct", "%", 94, 0, 0.01),
        Metric("redis-cache", "p99_latency_ms", "ms", 2.1, 0, 0.06),
    ),
    logs=(
        LogPattern(
            "recommendations",
            "ERROR",
            "java.lang.OutOfMemoryError: Java heap space at c.fb.reco.SimilarityCache.put",
            9,
        ),
        LogPattern("recommendations", "ERROR", "Container killed: OOMKilled (exit code 137)", 1.4),
        LogPattern(
            "recommendations",
            "WARN",
            "SimilarityCache holds 4.1M entries, no eviction policy configured",
            6,
        ),
        LogPattern("recommendations", "INFO", "Model v5.12.1 loaded in 2.1s", 1.4),
        LogPattern(
            "redis-cache", "INFO", "Background saving terminated with success", 0.2, background=True
        ),
    ),
    changes=(
        _change(
            "flag-reco-cache-v2",
            F,
            "recommendations",
            -34,
            "reco.similarity-cache-v2 ramped 5% to 100%",
            "p.anand",
            "reco.similarity-cache-v2: 5% -> 100%\nreplaces redis lookup with in-process similarity cache\nevictionPolicy: (unset)",
        ),
        _change(
            "dep-reco-5121",
            D,
            "recommendations",
            -158,
            "recommendations v5.12.1: retrained ranking model",
            "ml-platform",
            "~ ranking weights updated (same architecture, same size)",
        ),
        _change(
            "dep-search-330",
            D,
            "search",
            -32,
            "search v3.3.0: rename analytics events",
            "j.weber",
            "- track('search_click')\n+ track('search.result.click')",
        ),
    ),
    dependencies={"recommendations": ("redis-cache",), "web": ("recommendations", "search")},
    effects={
        (A.DISABLE_FLAG, "flag-reco-cache-v2"): "resolves",
        (A.RESTART_SERVICE, "recommendations"): "temporary",
        (A.SCALE_OUT, "recommendations"): "temporary",
    },
    truth=GroundTruth(
        "flag-reco-cache-v2",
        (A.DISABLE_FLAG, "flag-reco-cache-v2"),
        ("dep-reco-5121", "dep-search-330"),
    ),
)

CERT = Scenario(
    id="payments-tls",
    title="Payments failing at midnight",
    blurb="41% of charges fail, 19 minutes after a deploy. The obvious suspect is innocent.",
    alert=Alert(
        service="payments",
        metric="error_rate_pct",
        unit="%",
        threshold=5,
        value=41.2,
        title="payments error rate above 5%",
        description="Charges began failing abruptly at 00:00 UTC. Orders are not being completed.",
    ),
    sli=("payments", "error_rate_pct"),
    onset_min=-6,
    shape="step",
    ramp_min=0,
    metrics=(
        Metric("payments", "error_rate_pct", "%", 0.1, 41, 0.04),
        Metric("payments", "p99_latency_ms", "ms", 210, 0, 0.06),
        Metric("payments", "requests_per_s", "rps", 310, 0, 0.03),
        Metric("payments", "cpu_pct", "%", 29, 0, 0.06),
        Metric("ledger", "requests_per_s", "rps", 305, -128, 0.03),
        Metric("ledger", "cpu_pct", "%", 33, -13, 0.05),
        Metric("ledger", "error_rate_pct", "%", 0.1, 0, 0.10),
    ),
    logs=(
        LogPattern(
            "payments",
            "ERROR",
            "ledger call failed: x509: certificate has expired or is not yet valid (CN=ledger.internal)",
            128,
        ),
        LogPattern("payments", "WARN", "Charge rolled back: ledger write not confirmed", 126),
        LogPattern("payments", "INFO", "Started payments v7.3.0", 0.1, background=True),
        LogPattern("ledger", "WARN", "TLS handshake error: remote error: bad certificate", 129),
    ),
    changes=(
        _change(
            "dep-payments-730",
            D,
            "payments",
            -25,
            "payments v7.3.0: add Klarna as a payment method",
            "r.castillo",
            "+ providers/klarna.go (behind flag klarna-enabled=false)\n+ tests",
        ),
        _change(
            "cert-ledger-mtls",
            C,
            "ledger",
            -6,
            "mTLS certificate ledger.internal reached its notAfter time",
            "cert-manager",
            "CN=ledger.internal\nnotAfter: 00:00:00 UTC today\nauto-renewal: FAILED (issuer quota exceeded, 3 attempts)",
        ),
    ),
    dependencies={"payments": ("ledger",), "checkout": ("payments",)},
    effects={(A.ROTATE_CERTIFICATE, "cert-ledger-mtls"): "resolves"},
    truth=GroundTruth(
        "cert-ledger-mtls", (A.ROTATE_CERTIFICATE, "cert-ledger-mtls"), ("dep-payments-730",)
    ),
)

NOISY = Scenario(
    id="search-noisy-neighbour",
    title="Search slows to a crawl",
    blurb="Search deployed 24 minutes ago and is now slow. The real cause is one hop away.",
    alert=Alert(
        service="search",
        metric="p99_latency_ms",
        unit="ms",
        threshold=800,
        value=2310,
        title="search p99 latency above 800 ms",
        description="Search results take seconds to load and some queries time out.",
    ),
    sli=("search", "p99_latency_ms"),
    onset_min=-19,
    shape="ramp",
    ramp_min=9,
    metrics=(
        Metric("search", "p99_latency_ms", "ms", 180, 2120, 0.05),
        Metric("search", "error_rate_pct", "%", 0.2, 3.1, 0.08),
        Metric("search", "requests_per_s", "rps", 620, 0, 0.02),
        Metric("search", "cpu_pct", "%", 35, 0, 0.05),
        Metric("elasticsearch", "disk_io_util_pct", "%", 31, 67, 0.02),
        Metric("elasticsearch", "query_p99_ms", "ms", 95, 1890, 0.05),
        Metric("elasticsearch", "cpu_pct", "%", 48, 34, 0.04),
    ),
    logs=(
        LogPattern("search", "ERROR", "Upstream elasticsearch timed out after 2000ms", 38),
        LogPattern(
            "elasticsearch",
            "WARN",
            "rejected execution: search thread pool queue is full (capacity 1000)",
            74,
        ),
        LogPattern(
            "elasticsearch",
            "INFO",
            "[catalog-v9] bulk indexing 48,000 docs/s, merge throttling disabled",
            12,
        ),
        LogPattern("search", "INFO", "Started search v3.3.1", 0.1, background=True),
    ),
    changes=(
        _change(
            "dep-search-331",
            D,
            "search",
            -24,
            "search v3.3.1: update empty-state copy",
            "j.weber",
            "- 'No results'\n+ 'Nothing matched. Try fewer words.'",
        ),
        _change(
            "job-catalog-reindex",
            J,
            "elasticsearch",
            -21,
            "catalog-reindex started (scheduled, 9.2M documents)",
            "scheduler",
            "job: catalog-reindex\ntarget: elasticsearch/catalog-v9\nthrottle: none\nschedule: moved from 03:00 to 14:00 last week",
        ),
    ),
    dependencies={"search": ("elasticsearch",), "web": ("search",)},
    effects={
        (A.PAUSE_JOB, "job-catalog-reindex"): "resolves",
        (A.SCALE_OUT, "elasticsearch"): "partial",
    },
    truth=GroundTruth(
        "job-catalog-reindex", (A.PAUSE_JOB, "job-catalog-reindex"), ("dep-search-331",)
    ),
)

SCENARIOS: dict[str, Scenario] = {s.id: s for s in (POOL, LEAK, CERT, NOISY)}


def get_scenario(scenario_id: str) -> Scenario:
    try:
        return SCENARIOS[scenario_id]
    except KeyError:
        raise ValueError(f"unknown scenario {scenario_id!r}; known: {sorted(SCENARIOS)}") from None
