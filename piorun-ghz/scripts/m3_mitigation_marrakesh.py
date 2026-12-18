"""
Readout mitigation of GHZ jobs using the user's own M3 calibration jobs
(tag "M3 calibration") that were run right after each measurement job on
ibm_marrakesh, 13 Nov 2026. The backend is retired, but job results remain.

For each calibration job we read which bit every circuit prepared on every
measured qubit (count of X gates before the measurement) and what came out,
giving a 2x2 assignment matrix per qubit. Those matrices are inverted and
applied (tensored) to the measurement job. P(0..0), P(1..1) and the parity
are corrected exactly from the raw counts.

Usage:
    python mitygacja_m3_pary.py            # pairs from 13 Nov 2026
    python mitygacja_m3_pary.py JOB CALJOB # one specific pair
"""
import sys
import json
import warnings
import logging
logging.disable(logging.WARNING)
from datetime import datetime
import numpy as np
from qiskit_ibm_runtime import QiskitRuntimeService

warnings.filterwarnings("ignore")


# ---------- helpers ----------
def circuits_of(job):
    out = []
    for pub in job.inputs["pubs"]:
        out.append(pub.circuit if hasattr(pub, "circuit") else pub[0])
    return out


def counts_of(result):
    out = []
    for r in result:
        data = r.data
        ba = getattr(data, list(data.keys())[0])
        if ba.shape == ():
            out.append(ba.get_counts())
        else:
            for loc in np.ndindex(ba.shape):
                out.append(ba.get_counts(loc))
    return out


def measure_map(circ):
    """clbit index -> physical qubit, and prepared bit (X-gate parity) per qubit."""
    m, xcount = {}, {}
    for inst in circ.data:
        name = inst.operation.name
        if name == "x":
            q = circ.find_bit(inst.qubits[0]).index
            xcount[q] = xcount.get(q, 0) + 1
        elif name == "measure":
            q = circ.find_bit(inst.qubits[0]).index
            c = circ.find_bit(inst.clbits[0]).index
            m[c] = q
    order = [m[c] for c in sorted(m)]
    prepared = {q: xcount.get(q, 0) % 2 for q in order}
    return order, prepared


def bits_of(key, n):
    return [int(x) for x in reversed(key.replace(" ", ""))][:n]


# ---------- calibration ----------
def assignment_from_cal(cal_job):
    """Per physical qubit: A[meas, prep] from the M3 calibration circuits."""
    tallies = {}  # q -> 2x2 counts [meas][prep]
    for circ, cnt in zip(circuits_of(cal_job), counts_of(cal_job.result())):
        order, prepared = measure_map(circ)
        n = len(order)
        for key, c in cnt.items():
            b = bits_of(key, n)
            for i, q in enumerate(order):
                t = tallies.setdefault(q, np.zeros((2, 2)))
                t[b[i], prepared[q]] += c
    mats = {}
    for q, t in tallies.items():
        col = t.sum(axis=0)
        if col.min() == 0:
            continue  # this qubit never prepared in one of the states
        mats[q] = t / col
    return mats


# ---------- GHZ quantities ----------
def quantities(counts, order, inv=None):
    n = len(order)
    shots = sum(counts.values())
    p0 = p1 = par = 0.0
    for key, c in counts.items():
        b = bits_of(key, n)
        if inv is None:
            w0 = 1.0 if not any(b) else 0.0
            w1 = 1.0 if all(b) else 0.0
            wp = (-1) ** sum(b)
        else:
            w0 = np.prod([inv[order[i]][0, b[i]] for i in range(n)])
            w1 = np.prod([inv[order[i]][1, b[i]] for i in range(n)])
            wp = np.prod([inv[order[i]][0, b[i]] - inv[order[i]][1, b[i]]
                          for i in range(n)])
        p0 += c * w0
        p1 += c * w1
        par += c * wp
    return p0 / shots, p1 / shots, par / shots


def fit_coherence(parities, n):
    k = np.arange(len(parities))
    phi = k * np.pi / (2 * n)
    X = np.column_stack([np.cos(n * phi), np.sin(n * phi)])
    y = np.array(parities)
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    pred = X @ coef
    ss_res = float(np.sum((y - pred) ** 2))
    ss_tot = float(np.sum((y - y.mean()) ** 2)) or 1e-12
    return float(np.hypot(*coef)), 1 - ss_res / ss_tot


def analyse_pair(service, job_id, cal_id):
    """Job layout (qrem_v4): circuit 0 = population, circuits 1..4N = parity
    scan with phi_k = 2*pi*k/(4N). Each circuit keeps its own qubit mapping."""
    job = service.job(job_id)
    cal = service.job(cal_id)
    A = assignment_from_cal(cal)
    circs = circuits_of(job)
    counts = counts_of(job.result())
    maps = [measure_map(c)[0] for c in circs]
    n = len(maps[0])
    M = len(counts) - 1
    print(f"\n=== {job_id}  (calibration {cal_id}) ===")
    print(f"N={n}, parity points={M} (expected {4*n}), calibrated qubits={len(A)}")
    if M != 4 * n:
        print("  layout is not pop + 4N parity, skipped")
        return []
    errs = sorted(((A[q][1, 0] + A[q][0, 1]) / 2, q) for q in A)
    print("  readout error per qubit: median %.3f, worst %s" % (
        np.median([e for e, _ in errs]),
        ", ".join(f"q{q}={e:.3f}" for e, q in errs[-3:])))
    phis = 2 * np.pi * np.arange(M) / M
    row = {"job": job_id, "cal_job": cal_id, "N": n}
    for label in ("raw", "mitigated"):
        use = []
        for k in range(M + 1):
            order = maps[k]
            if label == "mitigated":
                if any(q not in A for q in order):
                    use.append(None)
                    continue
                inv = {q: np.linalg.inv(A[q]) for q in order}
            else:
                inv = None
            use.append(quantities(counts[k], order, inv))
        if use[0] is None:
            print(f"    {label}: population circuit not calibrated, skipped")
            continue
        p0, p1, _ = use[0]
        ks = [k for k in range(1, M + 1) if use[k] is not None]
        par = np.array([use[k][2] for k in ks])
        ph = phis[[k - 1 for k in ks]]
        C = 2.0 / len(par) * abs(np.sum(par * np.exp(-1j * n * ph)))
        F = (p0 + p1) / 2 + C / 2
        row[label] = {"F": round(F, 4), "P00": round(p0, 4), "P11": round(p1, 4),
                      "C": round(C, 4), "parity_points_used": len(ks)}
        print(f"    {label:9s} F={F:.4f}  P00+P11={p0+p1:.4f}  C={C:.4f}  "
              f"(parity points used {len(ks)}/{M})")
    return [row]


def find_pairs(service):
    """Pair each job with the 'M3 calibration' job created right after it."""
    jobs = service.jobs(limit=60, created_after=datetime(2026, 11, 13))
    jobs = sorted(jobs, key=lambda j: j.creation_date)
    pairs = []
    for a, b in zip(jobs, jobs[1:]):
        tags_b = [t.lower() for t in (b.tags or [])]
        tags_a = [t.lower() for t in (a.tags or [])]
        if any("m3" in t for t in tags_b) and not any("m3" in t for t in tags_a):
            pairs.append((a.job_id(), b.job_id()))
    return pairs


def main():
    service = QiskitRuntimeService()
    if len(sys.argv) == 3:
        pairs = [(sys.argv[1], sys.argv[2])]
    else:
        pairs = find_pairs(service)
        print("pairs found:", pairs)
    all_rows = []
    for job_id, cal_id in pairs:
        try:
            all_rows += analyse_pair(service, job_id, cal_id)
        except Exception as e:
            print(f"{job_id}: ERROR {type(e).__name__}: {e}")
    print("\n===== SUMMARY =====")
    print("N   job                    F_raw   F_mitigated")
    for r in all_rows:
        fr = r.get("raw", {}).get("F")
        fm = r.get("mitigated", {}).get("F")
        print(f"{r['N']:<3} {r['job']:<22} {fr}   {fm}")
    with open("mitygacja_m3_wyniki.json", "w") as f:
        json.dump(all_rows, f, indent=2)
    print("\nSaved: mitygacja_m3_wyniki.json")


if __name__ == "__main__":
    main()
