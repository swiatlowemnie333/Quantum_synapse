"""
GHZ personal-record attempt on ibm_fez, v3: stricter qubit selection + error bars.

1. Reads today's calibration of ibm_fez: lists "dead" qubits (readout error
   above DEAD_THRESHOLD) and the median errors.
2. For each size N, searches the coupling map for the best chain of N qubits
   (lowest combined readout + two-qubit gate error, dead qubits excluded).
3. Builds GHZ "center-out": H on the middle qubit, then CNOTs spread to both
   ends at once, so the circuit is about half as deep as a plain chain.
4. Measures population + parity scan (2N+2 phases) + 2 calibration circuits
   in the same job, with dynamical decoupling on.
5. Prints raw and readout-mitigated fidelity per N.

Usage:  python ghz_rekord_fez.py
It shows the plan and asks before sending (uses QPU time).
"""
import csv
import json
import logging
import warnings
import numpy as np
from qiskit import QuantumCircuit, transpile
from qiskit_ibm_runtime import QiskitRuntimeService, SamplerV2

warnings.filterwarnings("ignore")
logging.disable(logging.WARNING)

BACKEND = "ibm_fez"
SIZES = [16, 20, 24, 28]
SHOTS = 4096
DEAD_THRESHOLD = 0.08     # readout error above this = "dead" qubit (report only)
BEAM = 400
BOOT = 100                # bootstrap resamples for error bars
# Quality levels, strictest first: max readout error, max 2q (cz) error, max 1q (sx) error.
# For each N the strictest level that still gives a chain of N qubits is used.
LEVELS = [
    ("A (very strict)", 0.008, 0.0020, 0.00030),
    ("B (strict)",      0.012, 0.0030, 0.00050),
    ("C (good)",        0.020, 0.0050, 0.00100),
    ("C2 (good, no bad links)", 0.025, 0.0060, 0.00150),
    ("C3",              0.030, 0.0080, 0.00200),
    ("D (loose)",       0.080, 0.0200, 0.01000),
]


# ---------- calibration data ----------
def error_maps(backend):
    t = backend.target
    ro = {}
    for qargs, p in t["measure"].items():
        if p is not None and p.error is not None:
            ro[qargs[0]] = p.error
    twoq_name = next(g for g in ("cz", "ecr", "cx") if g in t.operation_names)
    e2 = {}
    for qargs, p in t[twoq_name].items():
        if p is not None and p.error is not None and p.error < 1:
            a, b = qargs
            e2[frozenset((a, b))] = min(p.error, e2.get(frozenset((a, b)), 1))
    e1 = {}
    if "sx" in t.operation_names:
        for qargs, p in t["sx"].items():
            if p is not None and p.error is not None:
                e1[qargs[0]] = p.error
    return ro, e2, e1, twoq_name


def best_chain(n, ro, e2, dead, max_e2=1.0):
    nbrs = {}
    for pair in e2:
        if e2[pair] > max_e2:
            continue
        a, b = tuple(pair)
        nbrs.setdefault(a, set()).add(b)
        nbrs.setdefault(b, set()).add(a)
    cost_q = {q: -np.log(max(1e-6, 1 - ro.get(q, 0.5))) for q in nbrs}
    beams = [((cost_q[q], (q,))) for q in nbrs if q not in dead]
    beams = sorted(beams)[:BEAM]
    for _ in range(n - 1):
        new = []
        for cost, path in beams:
            end = path[-1]
            for nb in nbrs[end]:
                if nb in path or nb in dead:
                    continue
                c = cost + cost_q[nb] - np.log(max(1e-6, 1 - e2[frozenset((end, nb))]))
                new.append((c, path + (nb,)))
        if not new:
            return None, None
        new.sort()
        seen, beams = set(), []
        for c, p in new:
            key = (frozenset(p), p[-1])
            if key not in seen:
                seen.add(key)
                beams.append((c, p))
            if len(beams) >= BEAM:
                break
    cost, path = beams[0]
    return list(path), float(np.exp(-cost))


# ---------- circuits ----------
def ghz_center_out(n):
    qc = QuantumCircuit(n)
    m = n // 2
    qc.h(m)
    left, right = m, m
    while left > 0 or right < n - 1:
        if right < n - 1:
            qc.cx(right, right + 1); right += 1
        if left > 0:
            qc.cx(left, left - 1); left -= 1
    return qc


def build(n):
    M = 2 * n + 2
    circs = []
    c = ghz_center_out(n); c.measure_all(); circs.append(c)
    for k in range(M):
        phi = 2 * np.pi * k / M
        c = ghz_center_out(n)
        for q in range(n):
            c.r(np.pi / 2, phi, q)
        c.measure_all()
        circs.append(c)
    c0 = QuantumCircuit(n); c0.measure_all()
    c1 = QuantumCircuit(n); c1.x(range(n)); c1.measure_all()
    return circs + [c0, c1]


# ---------- analysis ----------
def bits_matrix(pub_result):
    reg = list(pub_result.data.values())[0]
    return reg.to_bool_array().astype(np.int8)[:, ::-1]


def quantities(bits, inv=None):
    if inv is None:
        s = bits.sum(1)
        return float((s == 0).mean()), float((s == bits.shape[1]).mean()), \
            float(((-1.0) ** s).mean())
    w0 = np.ones(len(bits)); w1 = np.ones(len(bits)); wp = np.ones(len(bits))
    for i in range(bits.shape[1]):
        b = bits[:, i]
        w0 *= inv[i][0, b]; w1 *= inv[i][1, b]; wp *= inv[i][0, b] - inv[i][1, b]
    return float(w0.mean()), float(w1.mean()), float(wp.mean())


def fidelity(pop, parities, n):
    M = len(parities)
    phis = 2 * np.pi * np.arange(M) / M
    C = 2.0 / M * abs(np.sum(np.array(parities) * np.exp(-1j * n * phis)))
    return (pop[0] + pop[1]) / 2 + C / 2, C


def main():
    service = QiskitRuntimeService()
    backend = service.backend(BACKEND)
    ro, e2, e1, g2 = error_maps(backend)
    dead = {q for q, e in ro.items() if e > DEAD_THRESHOLD}
    print(f"Backend {backend.name}, two-qubit gate: {g2}")
    print(f"Readout error median {np.median(list(ro.values())):.4f}, "
          f"2q error median {np.median(list(e2.values())):.4f}")
    worst = sorted(ro.items(), key=lambda x: -x[1])[:8]
    print(f"'Dead' qubits today (readout > {DEAD_THRESHOLD:.0%}): {sorted(dead)}")
    print("Worst readout: " + ", ".join(f"q{q}={e:.3f}" for q, e in worst))

    print("\nQubits passing each level (readout + 1q gate), and longest chain found:")
    for name, max_ro, max_2q, max_1q in LEVELS:
        bad = {q for q in ro if ro[q] > max_ro or e1.get(q, 0) > max_1q}
        good = len(ro) - len(bad)
        longest = 0
        for n_try in (8, 12, 16, 20, 24, 28, 32):
            p_, _ = best_chain(n_try, ro, e2, bad, max_e2=max_2q)
            if p_ is None:
                break
            longest = n_try
        print(f"  {name:28s} good qubits {good:3d}   longest chain >= {longest}")
    if e1:
        print(f"  (1q sx error median {np.median(list(e1.values())):.5f})")
    print()

    pubs, plan = [], []
    for n in SIZES:
        path = None
        for name, max_ro, max_2q, max_1q in LEVELS:
            bad = {q for q in ro if ro[q] > max_ro or e1.get(q, 0) > max_1q}
            path, est = best_chain(n, ro, e2, bad, max_e2=max_2q)
            if path is not None:
                break
        if path is None:
            print(f"GHZ-{n}: no chain found at any level, skipped")
            continue
        worst_ro = max(ro[q] for q in path)
        worst_2q = max(e2[frozenset((a, b))] for a, b in zip(path, path[1:]))
        print(f"GHZ-{n}: level {name}: worst readout {worst_ro:.4f}, worst cz {worst_2q:.4f}")
        isa = transpile(build(n), backend, optimization_level=3,
                        initial_layout=path, seed_transpiler=1)
        d2 = max(c.depth(lambda i: i.operation.num_qubits == 2) for c in isa[:1])
        plan.append({"N": n, "level": name, "qubits": path, "start": len(pubs), "count": len(isa),
                     "chain_score": round(est, 4), "twoq_depth": d2})
        pubs += [(c,) for c in isa]
        print(f"GHZ-{n}: chain {path}  2q-depth {d2}  circuits {len(isa)}")

    print(f"\nTotal {len(pubs)} circuits x {SHOTS} shots. "
          f"Rough estimate: {len(pubs) / 60:.1f}-{len(pubs) / 40:.1f} min of QPU time.")
    print("Check your remaining minutes on the IBM Quantum 'Analytics' page first.")
    if input("Send to the quantum computer? (t/n): ").strip().lower() != "t":
        print("Not sent.")
        return

    sampler = SamplerV2(mode=backend)
    sampler.options.dynamical_decoupling.enable = True
    sampler.options.dynamical_decoupling.sequence_type = "XpXm"
    job = sampler.run(pubs, shots=SHOTS)
    print(f"job_id = {job.job_id()}  (waiting, may queue)")
    res = job.result()

    rows = []
    for p in plan:
        n, s, cnt = p["N"], p["start"], p["count"]
        b = [bits_matrix(res[s + i]) for i in range(cnt)]
        cal0, cal1 = b[-2], b[-1]
        inv, errs = [], []
        for i in range(n):
            p01 = cal0[:, i].mean(); p10 = 1 - cal1[:, i].mean()
            inv.append(np.linalg.inv(np.array([[1 - p01, p10], [p01, 1 - p10]])))
            errs.append((p01 + p10) / 2)
        mb = b[:-2]
        out = {"N": n, "job_id": job.job_id(), "backend": BACKEND, "method": "center-out + DD", "level": p["level"],
               "qubits": p["qubits"], "twoq_depth": p["twoq_depth"],
               "readout_err_median": round(float(np.median(errs)), 4),
               "readout_err_max": round(float(max(errs)), 4)}
        rng = np.random.default_rng(0)
        for label, m in (("raw", None), ("mit", inv)):
            pop = quantities(mb[0], m)
            par = [quantities(x, m)[2] for x in mb[1:]]
            F, C = fidelity(pop, par, n)
            boots = []
            for _ in range(BOOT):
                rs = [x[rng.integers(0, len(x), len(x))] for x in mb]
                bp = quantities(rs[0], m)
                bpar = [quantities(x, m)[2] for x in rs[1:]]
                boots.append(fidelity(bp, bpar, n)[0])
            out[f"F_{label}_err"] = round(float(np.std(boots)), 4)
            out[f"F_{label}"] = round(F, 4)
            out[f"P_{label}"] = round(pop[0] + pop[1], 4)
            out[f"C_{label}"] = round(C, 4)
        rows.append(out)
        def verdict(f, e):
            return "YES" if f - 2 * e > 0.5 else ("BORDERLINE" if f > 0.5 else "NO")
        print(f"\nGHZ-{n} [level {p['level']}]: "
              f"raw F={out['F_raw']:.4f} +/- {out['F_raw_err']:.4f} ({verdict(out['F_raw'], out['F_raw_err'])})"
              f"  ->  mitigated F={out['F_mit']:.4f} +/- {out['F_mit_err']:.4f}"
              f" ({verdict(out['F_mit'], out['F_mit_err'])})   readout worst {out['readout_err_max']:.3f}")

    with open("ghz_rekord_v3_wyniki.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    with open("ghz_rekord_v3_wyniki.json", "w") as f:
        json.dump(rows, f, indent=2)
    print("\nSaved: ghz_rekord_v3_wyniki.csv / .json")


if __name__ == "__main__":
    main()
