"""
GHZ "piorun" (lightning) v5 AUTO on ibm_fez: double strike, no questions.
Strike B is sent immediately after the strike A map arrives. Job B ends with a
second full mapping (A2), so you can see how much the chip drifted between A and B.

STRIKE A - mapping (fresh, cheap job, ~10 circuits on the whole chip):
  * all |0> and all |1> on all qubits      -> fresh readout error per qubit
  * Bell pairs on every coupler, done in a few parallel layers (edge colouring),
    measured in Z and in X basis            -> fresh quality of every connection
STRIKE B - energy:
  * "root" GHZ: start at the best qubit and grow as a branching tree over the
    fresh map; in every layer each entangled qubit may pass entanglement to one
    new neighbour, so the tree spreads in many directions at once (low depth)
  * "line" GHZ: the best chain from the centre outwards (the previous method)
  Both on the same sizes, in the same job, with readout calibration and
  dynamical decoupling, so the two methods are compared directly.

Usage:  python ghz_piorun_v4.py
Runs fully automatically (uses QPU time: about 2-3 RU per run).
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
SIZES = [20, 24, 28]
SHOTS = 4096
MAP_SHOTS = 2048
BOOT = 100
MAX_RO = 0.03          # fresh readout error limit for qubits in the GHZ
MAX_EDGE = 0.06        # fresh Bell-pair error limit for connections in the GHZ
IDLE_COST = 0.0015     # rough cost per qubit per layer of waiting
BEAM = 400


# ===================== chip graph =====================
def chip_edges(backend):
    t = backend.target
    g2 = next(g for g in ("cz", "ecr", "cx") if g in t.operation_names)
    edges = set()
    for qargs in t[g2]:
        if qargs is not None and len(qargs) == 2:
            edges.add(tuple(sorted(qargs)))
    return sorted(edges), backend.num_qubits


def colour_edges(edges):
    """Greedy edge colouring: each colour is a set of edges sharing no qubit."""
    colours = []
    for e in edges:
        for c in colours:
            if all(e[0] not in f and e[1] not in f for f in c):
                c.append(e)
                break
        else:
            colours.append([e])
    return colours


# ===================== strike A =====================
def mapping_circuits(nq, colours):
    circs = []
    c = QuantumCircuit(nq); c.measure_all(); circs.append(c)
    c = QuantumCircuit(nq); c.x(range(nq)); c.measure_all(); circs.append(c)
    for col in colours:
        for basis in ("Z", "X"):
            c = QuantumCircuit(nq)
            for a, b in col:
                c.h(a); c.cx(a, b)
                if basis == "X":
                    c.h(a); c.h(b)
            c.measure_all()
            circs.append(c)
    return circs


def bits_matrix(pub_result):
    reg = list(pub_result.data.values())[0]
    return reg.to_bool_array().astype(np.int8)[:, ::-1]


def analyse_map(res, nq, colours):
    b0, b1 = bits_matrix(res[0]), bits_matrix(res[1])
    ro = {q: float((b0[:, q].mean() + (1 - b1[:, q].mean())) / 2) for q in range(nq)}
    edge_err = {}
    k = 2
    for col in colours:
        bz, bx = bits_matrix(res[k]), bits_matrix(res[k + 1])
        k += 2
        for a, b in col:
            same_z = float((bz[:, a] == bz[:, b]).mean())
            same_x = float((bx[:, a] == bx[:, b]).mean())
            edge_err[(a, b)] = 1 - (same_z + same_x) / 2
    return ro, edge_err


# ===================== strike B: layouts =====================
def neighbours(edge_err, bad):
    nb = {}
    for (a, b), e in edge_err.items():
        if e > MAX_EDGE or a in bad or b in bad:
            continue
        nb.setdefault(a, []).append((b, e))
        nb.setdefault(b, []).append((a, e))
    return nb


def grow_tree(root, n, nb, ro):
    """Layer-by-layer growth. Returns order (list of physical qubits) and
    schedule: list of layers, each a list of (parent_index, child_index)."""
    order = [root]
    index = {root: 0}
    layers = []
    while len(order) < n:
        used, layer = set(), []
        cands = []
        for p in order:
            for c, e in nb.get(p, []):
                if c not in index:
                    cands.append((e + ro[c], p, c))
        if not cands:
            return None, None
        cands.sort()
        for _, p, c in cands:
            if p in used or c in used or c in index:
                continue
            used.add(p); used.add(c)
            index[c] = len(order); order.append(c)
            layer.append((index[p], index[c]))
            if len(order) == n:
                break
        layers.append(layer)
    return order, layers


def tree_score(order, layers, nb, ro):
    err = sum(ro[q] for q in order)
    emap = {(a, b): e for a in nb for b, e in nb[a]}
    for layer in layers:
        for pi, ci in layer:
            err += emap[(order[pi], order[ci])]
    return err + IDLE_COST * len(layers) * len(order)


def best_tree(n, nb, ro):
    best = None
    for root in nb:
        order, layers = grow_tree(root, n, nb, ro)
        if order is None:
            continue
        s = tree_score(order, layers, nb, ro)
        if best is None or s < best[0]:
            best = (s, order, layers)
    return best


def best_chain(n, nb, ro):
    beams = sorted((ro[q], (q,)) for q in nb)[:BEAM]
    for _ in range(n - 1):
        new = []
        for cost, path in beams:
            for nbq, e in nb[path[-1]]:
                if nbq not in path:
                    new.append((cost + ro[nbq] + e, path + (nbq,)))
        if not new:
            return None
        new.sort()
        seen, beams = set(), []
        for c, p in new:
            key = (frozenset(p), p[-1])
            if key not in seen:
                seen.add(key); beams.append((c, p))
            if len(beams) >= BEAM:
                break
    return list(beams[0][1])


# ===================== strike B: circuits =====================
def ghz_from_layers(n, layers):
    qc = QuantumCircuit(n)
    qc.h(0)
    for layer in layers:
        for p, c in layer:
            qc.cx(p, c)
    return qc


def line_center_out(path):
    """Return (order, layers) for centre-out growth along a chain."""
    n = len(path)
    m = n // 2
    order, idx, layers = [path[m]], {path[m]: 0}, []
    left, right = m, m
    while left > 0 or right < n - 1:
        layer = []
        if right < n - 1:
            right += 1; idx[path[right]] = len(order); order.append(path[right])
            layer.append((idx[path[right - 1]], idx[path[right]]))
        if left > 0:
            left -= 1; idx[path[left]] = len(order); order.append(path[left])
            layer.append((idx[path[left + 1]], idx[path[left]]))
        layers.append(layer)
    return order, layers


def build(n, layers):
    M = 2 * n + 2
    circs = []
    c = ghz_from_layers(n, layers); c.measure_all(); circs.append(c)
    for k in range(M):
        phi = 2 * np.pi * k / M
        c = ghz_from_layers(n, layers)
        for q in range(n):
            c.r(np.pi / 2, phi, q)
        c.measure_all()
        circs.append(c)
    c0 = QuantumCircuit(n); c0.measure_all()
    c1 = QuantumCircuit(n); c1.x(range(n)); c1.measure_all()
    return circs + [c0, c1]


# ===================== analysis =====================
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
    return (pop[0] + pop[1]) / 2 + C / 2


def evaluate(b, n):
    cal0, cal1 = b[-2], b[-1]
    inv = []
    for i in range(n):
        p01 = cal0[:, i].mean(); p10 = 1 - cal1[:, i].mean()
        inv.append(np.linalg.inv(np.array([[1 - p01, p10], [p01, 1 - p10]])))
    mb = b[:-2]
    rng = np.random.default_rng(0)
    out = {}
    for label, m in (("raw", None), ("mit", inv)):
        F = fidelity(quantities(mb[0], m), [quantities(x, m)[2] for x in mb[1:]], n)
        boots = []
        for _ in range(BOOT):
            rs = [x[rng.integers(0, len(x), len(x))] for x in mb]
            boots.append(fidelity(quantities(rs[0], m),
                                  [quantities(x, m)[2] for x in rs[1:]], n))
        out[label] = (F, float(np.std(boots)))
    return out


AUTO = True
MAX_CIRCUITS = 400      # safety cap: never send more than this in strike B


def ask(msg):
    if AUTO:
        print(msg + " -> auto: YES")
        return True
    return input(msg + " (t/n): ").strip().lower() == "t"


# ===================== main =====================
def main():
    service = QiskitRuntimeService()
    backend = service.backend(BACKEND)
    edges, nq = chip_edges(backend)
    colours = colour_edges(edges)
    mcircs = mapping_circuits(nq, colours)
    misa = transpile(mcircs, backend, optimization_level=1,
                     initial_layout=list(range(nq)), seed_transpiler=1)
    print(f"STRIKE A (mapping): {len(misa)} circuits on all {nq} qubits, "
          f"{len(edges)} connections in {len(colours)} parallel layers.")
    if not ask("Send strike A?"):
        return
    jobA = SamplerV2(mode=backend).run([(c,) for c in misa], shots=MAP_SHOTS)
    print(f"job A = {jobA.job_id()}  (waiting)")
    ro, edge_err = analyse_map(jobA.result(), nq, colours)
    with open("piorun_mapa.json", "w") as f:
        json.dump({"job": jobA.job_id(), "readout": ro,
                   "edges": {f"{a}-{b}": e for (a, b), e in edge_err.items()}}, f, indent=1)

    bad = {q for q, e in ro.items() if e > MAX_RO}
    dead = sorted(q for q, e in ro.items() if e > 0.08)
    print(f"\nFresh map: readout median {np.median(list(ro.values())):.4f}, "
          f"Bell-pair error median {np.median(list(edge_err.values())):.4f}")
    print(f"Dead qubits now (>8%): {dead}")
    print(f"Qubits excluded (> {MAX_RO:.0%}): {len(bad)}")
    nb = neighbours(edge_err, bad)

    pubs, plan = [], []
    for n in SIZES:
        tr = best_tree(n, nb, ro)
        ch = best_chain(n, nb, ro)
        for method, lay in (("root", tr), ("line", ch)):
            if lay is None:
                print(f"GHZ-{n} {method}: no layout found, skipped")
                continue
            if method == "root":
                _, order, layers = lay
            else:
                order, layers = line_center_out(lay)
            isa = transpile(build(n, layers), backend, optimization_level=3,
                            initial_layout=order, seed_transpiler=1)
            d2 = isa[0].depth(lambda i: i.operation.num_qubits == 2)
            plan.append({"N": n, "method": method, "qubits": order, "layers": len(layers),
                         "twoq_depth": d2, "start": len(pubs), "count": len(isa)})
            pubs += [(c,) for c in isa]
            print(f"GHZ-{n} {method:4s}: {len(layers)} layers, 2q-depth {d2}, qubits {order}")

    remap_start = len(pubs)
    pubs += [(c,) for c in misa]
    if len(pubs) > MAX_CIRCUITS:
        print(f"Too many circuits ({len(pubs)} > {MAX_CIRCUITS}), stopping.")
        return
    print(f"\nSTRIKE B: {len(pubs)} circuits x {SHOTS} shots (incl. {len(misa)} re-mapping circuits).")
    if not ask("Send strike B?"):
        return
    sampler = SamplerV2(mode=backend)
    sampler.options.dynamical_decoupling.enable = True
    sampler.options.dynamical_decoupling.sequence_type = "XpXm"
    jobB = sampler.run(pubs, shots=SHOTS)
    print(f"job B = {jobB.job_id()}  (waiting)")
    res = jobB.result()

    ro2, edge2 = analyse_map([res[remap_start + i] for i in range(len(misa))], nq, colours)
    dro = {q: ro2[q] - ro[q] for q in ro}
    moved = sorted(((abs(d), q) for q, d in dro.items()), reverse=True)
    dead2 = sorted(q for q, e in ro2.items() if e > 0.08)
    used = set(q for p in plan for q in p["qubits"])
    print("\n===== DRIFT between strike A and strike B =====")
    print(f"Dead before: {dead}   dead after: {dead2}")
    print(f"Qubits whose readout changed by > 1 percentage point: "
          f"{sum(1 for d, _ in moved if d > 0.01)} of {nq}")
    print("Biggest changes: " + ", ".join(f"q{q} {ro[q]:.3f}->{ro2[q]:.3f}" for _, q in moved[:6]))
    went_bad = sorted(q for q in used if ro2[q] > MAX_RO)
    print(f"Qubits used in GHZ that went bad during the wait: {went_bad if went_bad else 'none'}")
    with open("piorun_mapa_po.json", "w") as f:
        json.dump({"job": "B", "readout": ro2,
                   "edges": {f"{a}-{b}": e for (a, b), e in edge2.items()}}, f, indent=1)

    rows = []
    for p in plan:
        b = [bits_matrix(res[p["start"] + i]) for i in range(p["count"])]
        r = evaluate(b, p["N"])
        row = {"N": p["N"], "method": p["method"], "layers": p["layers"],
               "twoq_depth": p["twoq_depth"],
               "F_raw": round(r["raw"][0], 4), "F_raw_err": round(r["raw"][1], 4),
               "F_mit": round(r["mit"][0], 4), "F_mit_err": round(r["mit"][1], 4),
               "jobA": jobA.job_id(), "jobB": jobB.job_id(), "qubits": p["qubits"]}
        rows.append(row)

    print("\n===== RESULT: root vs line =====")
    print("N   method  layers  F_raw            F_mitigated")
    for r in rows:
        print(f"{r['N']:<3} {r['method']:<6}  {r['layers']:<6}  "
              f"{r['F_raw']:.4f} +/- {r['F_raw_err']:.4f}  "
              f"{r['F_mit']:.4f} +/- {r['F_mit_err']:.4f}")
    with open("piorun_v5_wyniki.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    print("\nSaved: piorun_mapa.json, piorun_mapa_po.json, piorun_v5_wyniki.csv")


if __name__ == "__main__":
    main()
