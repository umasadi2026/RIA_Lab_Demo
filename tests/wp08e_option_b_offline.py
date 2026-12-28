"""D38 successor bindings and simulation only. No dispatch or grant reader."""
from dataclasses import asdict
from time import monotonic_ns
from uuid import uuid4

from tests import wp08e_execution as e, wp08e_option_b as c, wp08e_successor as prior
from tests.wp08e_preparation import canonical, digest, require, _decode, save

p = e.p
HOME = e.PROJECT / "runtime/wp08_e5_option_b_v3"
COUNT = e.PROJECT / "runtime/wp08_e5_count_v3"
FORMAL = e.PROJECT / "runtime/wp08_e5_formal_v3"
STOPPED_V2 = "dc69d44b39f449ce83ef98b88bf1c10bbf7f108677ae102c1439bce81e63530e"
INVENTORY_V2 = "43233df88c7014423f09863c151781e63c267bdd35ff7a69a83c1c96e848e51a"


def plan():
    previous = e._file(e.SUCCESSOR, "inventory.json")
    require(digest(previous) == INVENTORY_V2)
    old = _decode(previous)
    require(canonical(prior.inventory(old["preflight"], old["offline"])) == previous)
    require(len(e.inspect(STOPPED_V2)["files"]) == 49)
    rows, seen = [], set()
    for slot, b in enumerate(p.formal_plan(), 11):
        raw = p.inputs.read_packet(p.methods._ROOT, p.methods._PIN, b.experiment)
        body, count, catalog = c.payloads(b, raw, c.BATCH, slot)
        ids = _decode(catalog)["links"]
        require(seen.isdisjoint(ids))
        seen.update(ids)
        spec = canonical(_decode(body)["text"]["format"]["schema"])
        rows.append(dict(slot=slot, binding=asdict(b), catalog=digest(catalog), ids=len(ids),
                         generation=digest(body), counting=digest(count), schema=digest(spec)))
    return dict(batch=c.BATCH, contract="3.0", catalog=c.VERSION, prompt=digest(c.PROMPT.encode()),
                roots=[r.relative_to(e.PROJECT).as_posix() for r in (HOME, COUNT, FORMAL)],
                order=p.ORDER, packets=rows, predecessor=INVENTORY_V2, original=e.ORIGINAL,
                stopped=[prior.STOPPED, STOPPED_V2], proposed=e.POLICY, counting=c.counts.POLICY,
                implementation={name: digest(e._file(e.PROJECT, name)) for name in (
                    *prior.FILES, "tests/wp08e_option_b.py", "tests/wp08e_option_b_offline.py",
                    "tests/unit/test_wp08e_option_b.py")},
                authorized_requests=0, authorized_nanos=0)


class SimulationBatch(p.Batch):
    """Use the established simulation ticket, journal format and restart inspector."""

    def __init__(self, root, plan):
        super().__init__(root, plan)
        require(all(b.experiment not in p.inputs.VARIANTS for b in plan))
        require(not any(root.is_relative_to(r) for r in (
            HOME, COUNT, FORMAL, e.HISTORY, e.ROOT, e.SUCCESSOR, p.methods._ROOT,
            HOME.parent / "wp08_e5_formal_v4", HOME.parent / "wp08_e5_count_v4",
            HOME.parent / "wp08_e5_prep_v4")))
        self.batch = digest(canonical([c.VERSION, c.PROMPT, self.batch, "final-offline"]))

    def simulate(self, ticket=None, *, replies=(), bounds=()):
        p._check(self.plan, ticket, self.batch)
        require(len(replies) == len(bounds) == 5 and all(type(r) is p.Reply for r in replies))
        for bound in bounds:
            p.reserve(0, 0, 0, bound)
        require(not any(self.root.iterdir()))
        pins = {}
        e._keep(self.root, pins, "batch.json", canonical(dict(
            batch=self.batch, ticket=asdict(ticket), plan=[asdict(b) for b in self.plan],
            bounds=bounds, actual_calls=0, actual_nanos=0)))
        budget = dict(calls=0, reserved=0, spent=0, elapsed=0)
        for slot, (method, n) in enumerate(p.ORDER, 1):
            p._check(self.plan, ticket, self.batch)
            require(_decode(self._index())["files"] == pins)
            binding = self.plan[n]
            folder = self.root / str(slot)
            folder.mkdir(mode=0o700)
            attempt = str(uuid4())
            start = canonical(dict(slot=slot, method=method, attempt=attempt, utc=p._now(),
                                   binding=asdict(binding), batch=self.batch))
            save(folder / "start.json", start)
            require(e._file(folder, "start.json") == start)
            end = dict(start=digest(start), status="rejected", files={})
            files = end["files"]
            began = monotonic_ns()
            stage = "input"
            try:
                raw = self._packet(binding)
                e._keep(folder, files, "input.json", raw)
                if method != "C":
                    view = p.methods._render(method, raw, binding.experiment, binding.packet_sha256)
                    display = c.panel(raw, view)
                    e._keep(folder, files, "view.json", canonical(dict(
                        fields=asdict(view.fields), rules=view.rules, assessment=_decode(view.assessment),
                        method=method)))
                else:
                    stage = "reservation"
                    expected = c.payloads(binding, raw, self.batch, slot)
                    body, count, catalog = expected
                    e._keep(folder, files, "request.json", body)
                    e._keep(folder, files, "catalog.json", catalog)
                    require(n == budget["calls"])
                    amount = p.reserve(n, budget["reserved"], budget["elapsed"], bounds[n])
                    e._keep(folder, files, "reservation.json", canonical(dict(
                        call=n+1, nanos=amount, measured_fixture=bounds[n], start=end["start"],
                        request=digest(body), counting=digest(count), catalog=digest(catalog),
                        timeout_ms=p.TIMEOUT_MS, retries=0, simulated=True)))
                    budget["calls"] += 1
                    budget["reserved"] += amount
                    p._check(self.plan, ticket, self.batch)
                    require(self._packet(binding) == raw and e._file(folder,"request.json") == body)
                    stage = "transport"
                    reply = replies[n]
                    require(type(reply.elapsed_ms) is int and reply.elapsed_ms >= 0
                            and type(reply.body) is bytes)
                    budget["elapsed"] += reply.elapsed_ms
                    end.update(status="usage_unknown", elapsed_ms=reply.elapsed_ms,
                               http_status=reply.http_status, response_sha256=digest(reply.body))
                    if reply.elapsed_ms >= p.TIMEOUT_MS:
                        raise TimeoutError
                    stage = "usage"
                    obj = e._account(reply, bounds[n], folder, files, end, budget, "fixture-only")
                    end["status"] = "rejected"
                    e._keep(folder, files, "metadata.json", canonical(dict(simulated=True, attempt=attempt)))
                    stage = "response"
                    answer = e.transport.final_text(obj)
                    e._keep(folder, files, "final.bin", answer)
                    # Preserve earlier coverage even if a later field stops
                    # collection. Never put technical flags in the masked view.
                    end["coverage"] = {}
                    display, links = c.validate(binding, answer, self.batch, slot, expected,
                                                coverage=end["coverage"])
                    e._keep(folder, files, "citations.json", links)
                stage = "release"
                p._check(self.plan, ticket, self.batch)
                require(self._packet(binding) == raw and e._file(folder, "start.json") == start
                        and all(digest(e._file(folder, k)) == h for k, h in files.items()))
                e._keep(folder, files, "panel.json", display)
                end["status"] = "complete"
            except c.Rejection as exc:
                end["failure"] = str(exc)
            except TimeoutError:
                end.update(status="timeout", failure="transport/response/timeout")
            except Exception:
                end["failure"] = f"{stage}/slot/invalid"
            end.update(utc=p._now(), duration_ns=monotonic_ns()-began, simulated_budget=budget.copy(),
                       fallback=None if end["status"] == "complete" else "current_review_only")
            hashes = dict(files)
            e._keep(folder, hashes, "end.json", canonical(end))
            pins[f"{slot}/start.json"] = end["start"]
            pins.update({f"{slot}/{k}": v for k,v in hashes.items()})
            if end["status"] != "complete":
                break
        return self.freeze(pins)
