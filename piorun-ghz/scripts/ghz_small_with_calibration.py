"""
New GHZ fidelity measurement with readout calibration in the SAME job.

For each size N:
  - circuit 0: GHZ population (measure in Z)
  - circuits 1..4N: parity scan, R(pi/2, phi) on every qubit, phi = 2*pi*k/(4N)
  - 2 calibration circuits on the same physical qubits: all |0>, all |1>
Fidelity F = (P(0..0)+P(1..1))/2 + C/2, C = amplitude of cos(N*phi).
Readout mitigation: tensored inverse of the per-qubit 2x2 matrices measured
by the calibration circuits of the same job (same minute, same qubits).

Usage:  python ghz_6_8_12_z_kalibracja.py
Edit SIZES to change sizes. Uses QPU time from your plan: it asks first.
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
SIZES = [6, 8, 12]
SHOTS = 4096


def ghz(n):
    qc = QuantumCircuit(n)
    qc.h(0)
    for i in range(n - 1):
        qc.cx(i, i + 1)
    return qc


def build(n):
    circs = []
    c = ghz(n); c.measure_all(); circs.append(c)
    M = 4 * n
    for k in range(M):
        phi = 2 * np.pi * k / M
        c = ghz(n)
        for q in range(n):
            c.r(np.pi / 2, phi, q)
        c.measure_all()
        circs.append(c)
    c0 = QuantumCircuit(n); c0.measure_all()
    c1 = QuantumCircuit(n); c1.x(range(n)); c1.measure_all()
    return circs, [c0, c1]


def bits_matrix(pub_result):
    reg = list(pub_result.data.values())[0]
    return reg.to_bool_array().astype(np.int8)[:, ::-1]  # column i = clbit i


def quantities(bits, inv=None):
    """P(0..0), P(1..1), <Z..Z>; tensored-mitigated if inv (list of 2x2) given."""
    if inv is None:
        s = bits.sum(1)
        return float((s == 0).mean()), float((s == bits.shape[1]).mean()), \
            float(((-1.0) ** s).mean())
    n = bits.shape[1]
    w0 = np.ones(len(bits)); w1 = np.ones(len(bits)); wp = np.ones(len(bits))
    for i in range(n):
        b = bits[:, i]
        w0 *= inv[i][0, b]
        w1 *= inv[i][1, b]
        wp *= inv[i][0, b] - inv[i][1, b]
    return float(w0.mean()), float(w1.mean()), float(wp.mean())


def fidelity(pop, parities, n):
    M = len(parities)
    phis = 2 * np.pi * np.arange(M) / M
    C = 2.0 / M * abs(np.sum(np.array(parities) * np.exp(-1j * n * phis)))
    return (pop[0] + pop[1]) / 2 + C / 2, C


def main():
    service = QiskitRuntimeService()
    backend = service.backend(BACKEND)
    print(f"Backend: {backend.name}")

    pubs, plan = [], []
    for n in SIZES:
        circs, cals = build(n)
        first = transpile(circs[0], backend, optimization_level=3, seed_transpiler=1)
        layout = first.layout.initial_index_layout()[:n]
        isa = transpile(circs + cals, backend, optimization_level=3,
                        initial_layout=layout, seed_transpiler=1)
        start = len(pubs)
        pubs += [(c,) for c in isa]
        plan.append({"N": n, "qubits": layout, "start": start, "count": len(isa)})
        print(f"GHZ-{n}: {len(isa)} circuits on qubits {layout}")

    print(f"\nTotal: {len(pubs)} circuits x {SHOTS} shots on {BACKEND}.")
    print("Rough estimate: 1-3 minutes of QPU time from your monthly allowance.")
    if input("Send to the quantum computer? (t/n): ").strip().lower() != "t":
        print("Not sent.")
        return

    job = SamplerV2(mode=backend).run(pubs, shots=SHOTS)
    print(f"job_id = {job.job_id()}  (waiting, may queue)")
    res = job.result()

    rows = []
    for p in plan:
        n, s, cnt = p["N"], p["start"], p["count"]
        b = [bits_matrix(res[s + i]) for i in range(cnt)]
        cal0, cal1 = b[-2], b[-1]
        inv, errs = [], []
        for i in range(n):
            p01 = cal0[:, i].mean()          # read 1 when prepared 0
            p10 = 1 - cal1[:, i].mean()      # read 0 when prepared 1
            A = np.array([[1 - p01, p10], [p01, 1 - p10]])
            inv.append(np.linalg.inv(A))
            errs.append((p01 + p10) / 2)
        main_b = b[:-2]
        out = {"N": n, "job_id": job.job_id(), "backend": BACKEND,
               "qubits": p["qubits"],
               "readout_err_median": round(float(np.median(errs)), 4),
               "readout_err_max": round(float(max(errs)), 4)}
        for label, m in (("raw", None), ("mit", inv)):
            pop = quantities(main_b[0], m)
            par = [quantities(x, m)[2] for x in main_b[1:]]
            F, C = fidelity(pop, par, n)
            out[f"F_{label}"] = round(F, 4)
            out[f"P_{label}"] = round(pop[0] + pop[1], 4)
            out[f"C_{label}"] = round(C, 4)
        rows.append(out)
        print(f"\nGHZ-{n}: raw F={out['F_raw']:.4f}  ->  mitigated F={out['F_mit']:.4f}"
              f"   (readout error median {out['readout_err_median']:.3f},"
              f" worst {out['readout_err_max']:.3f})")
        print(f"   entanglement witness F>0.5: raw {'YES' if out['F_raw'] > 0.5 else 'NO'},"
              f" mitigated {'YES' if out['F_mit'] > 0.5 else 'NO'}")

    with open("ghz_nowy_pomiar_wyniki.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    with open("ghz_nowy_pomiar_wyniki.json", "w") as f:
        json.dump(rows, f, indent=2)
    print("\nSaved: ghz_nowy_pomiar_wyniki.csv / .json")


if __name__ == "__main__":
    main()
