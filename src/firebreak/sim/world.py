"""The simulated environment.

``World`` is a pure function of ``(scenario, seed, applied actions)``. It holds no mutable state,
so the graph only has to checkpoint the list of actions. Rewinding a LangGraph thread therefore
rewinds production along with it, which is what makes the "try the other option" flow possible.
"""

from __future__ import annotations

import hashlib
import math
import random
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from firebreak.models import ActionKind, AppliedAction, Change, ChangeKind, Series
from firebreak.sim.scenarios import Metric, Scenario

WINDOW_START = -60
MINUTES_PER_ACTION = 15  # how long we watch after each action before judging it

ACTION_FOR_CHANGE: dict[ChangeKind, ActionKind] = {
    ChangeKind.DEPLOY: ActionKind.ROLLBACK_DEPLOY,
    ChangeKind.FLAG: ActionKind.DISABLE_FLAG,
    ChangeKind.JOB: ActionKind.PAUSE_JOB,
    ChangeKind.CERTIFICATE: ActionKind.ROTATE_CERTIFICATE,
}


@dataclass(frozen=True)
class LogCluster:
    service: str
    level: str
    message: str
    count: int
    first_seen: int


class World:
    def __init__(
        self, scenario: Scenario, actions: Sequence[AppliedAction] = (), seed: int = 0
    ) -> None:
        self.scenario = scenario
        self.actions = tuple(actions)
        self.seed = seed
        self.now = MINUTES_PER_ACTION * len(self.actions)
        self._intensity = self._simulate_fault()

    # -- fault dynamics ----------------------------------------------------------------

    def _simulate_fault(self) -> dict[int, tuple[float, float]]:
        """Fault intensity and fault age (minutes since it last restarted) per minute."""
        s = self.scenario
        pending = {round(a.at_min): a for a in self.actions}
        out: dict[int, tuple[float, float]] = {}
        started: float = s.onset_min
        cap = 1.0
        healed_at: int | None = None
        level = 0.0
        for t in range(WINDOW_START, self.now + 1):
            if healed_at is not None:
                level *= math.exp(-1 / 2.5)
            else:
                target = self._shape(t - started) * cap
                level = target if target >= level else level + (target - level) * 0.4
            out[t] = (level, max(0.0, t - started) if healed_at is None else 0.0)
            action = pending.get(t)
            if action is None or healed_at is not None:
                continue
            match s.effects.get((action.kind, action.target)):
                case "resolves":
                    healed_at = t
                case "temporary":
                    # Symptoms clear, then the untouched cause builds up again.
                    started, level = t + 3, 0.0
                case "partial":
                    cap = min(cap, 0.55)
                case None:
                    pass
        return out

    def _shape(self, age: float) -> float:
        if age <= 0:
            return 0.0
        if self.scenario.shape == "step":
            return 1 - math.exp(-age / 1.2)
        return min(1.0, age / self.scenario.ramp_min)

    def _noise(self, *key: object) -> float:
        digest = hashlib.sha256(repr((self.seed, self.scenario.id, *key)).encode()).digest()
        return random.Random(digest).gauss(0, 1)

    # -- observations ------------------------------------------------------------------

    def _metric(self, service: str, name: str) -> Metric:
        for m in self.scenario.metrics:
            if (m.service, m.name) == (service, name):
                return m
        raise KeyError(f"{service} has no metric {name!r}")

    def list_metrics(self, service: str) -> list[str]:
        return [m.name for m in self.scenario.metrics if m.service == service]

    def series(self, service: str, name: str) -> Series:
        m = self._metric(service, name)
        points: list[tuple[float, float]] = []
        for t, (level, age) in self._intensity.items():
            response = level * ((age % 11) / 11) if m.sawtooth and level > 0 else level
            value = m.base + m.amplitude * response
            if m.drift and t >= m.drift[0]:
                value += m.base * m.drift[1] * min(1.0, (t - m.drift[0]) / 4)
            value *= 1 + m.noise * self._noise(service, name, t)
            if m.unit == "%":
                value = min(100.0, value)
            points.append((float(t), round(max(0.0, value), 2)))
        baseline = statistics.median(v for t, v in points if t < WINDOW_START + 15)
        # A crash loop is best described by its peak, a level shift by its recent median.
        recent = [v for _, v in points[-12 if m.sawtooth else -4 :]]
        current = max(recent) if m.sawtooth else statistics.median(recent)
        alert = self.scenario.alert
        is_sli = (service, name) == (alert.service, alert.metric)
        return Series(
            metric=name,
            service=service,
            unit=m.unit,
            points=points,
            baseline=round(baseline, 2),
            current=round(current, 2),
            threshold=alert.threshold if is_sli else None,
        )

    def sli(self) -> Series:
        return self.series(*self.scenario.sli)

    def logs(self, service: str) -> list[LogCluster]:
        """Log lines grouped by template over the last 30 minutes, noisiest first."""
        clusters: list[LogCluster] = []
        for p in self.scenario.logs:
            if p.service != service:
                continue
            count, first_seen = 0.0, None
            for t in range(max(WINDOW_START, self.now - 30), self.now + 1):
                rate = p.per_min * (1.0 if p.background else self._intensity[t][0])
                if rate > 0.05 * p.per_min and first_seen is None:
                    first_seen = t
                count += rate * (1 + 0.1 * self._noise("log", service, p.message, t))
            if first_seen is not None and round(count) > 0:
                clusters.append(LogCluster(service, p.level, p.message, round(count), first_seen))
        order = {"ERROR": 0, "WARN": 1, "INFO": 2}
        return sorted(clusters, key=lambda c: (order[c.level], -c.count))

    def changes(self, kind: ChangeKind, service: str | None = None) -> list[Change]:
        return [
            c
            for c in self.scenario.changes
            if c.kind == kind and (service is None or c.service == service)
        ]

    def change(self, change_id: str) -> Change:
        for c in self.scenario.changes:
            if c.id == change_id:
                return c
        raise KeyError(f"no change with ID {change_id!r}")

    def dependencies(self, service: str) -> tuple[str, ...]:
        return self.scenario.dependencies.get(service, ())

    def dependents(self, service: str) -> tuple[str, ...]:
        return tuple(s for s, deps in self.scenario.dependencies.items() if service in deps)

    # -- control plane -----------------------------------------------------------------

    def valid_targets(self, kind: ActionKind) -> set[str]:
        if kind in (ActionKind.RESTART_SERVICE, ActionKind.SCALE_OUT):
            return self.scenario.services
        return {c.id for c in self.scenario.changes if ACTION_FOR_CHANGE[c.kind] == kind}

    def apply(self, kind: ActionKind, target: str) -> World:
        """Return the world 15 minutes after the action. ``self`` is left untouched."""
        if target not in self.valid_targets(kind):
            raise ValueError(f"{kind} cannot target {target!r}")
        action = AppliedAction(kind=kind, target=target, at_min=self.now)
        return World(self.scenario, (*self.actions, action), self.seed)
