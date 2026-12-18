# Piorun: fresh-map, tree-grown GHZ states on IBM quantum hardware

**Result:** on IBM's 156-qubit `ibm_fez`, growing a 20-qubit GHZ state as a
branching tree over a freshly mapped chip gave a raw fidelity of
**0.567 ± 0.004** (repeat: **0.562 ± 0.005**), against **0.515 / 0.521** for the
best centre-out line in the same jobs. The tree won at 20, 24 and 28 qubits in
both runs. Raw means no error mitigation; F > 0.5 certifies genuine
N-qubit entanglement.

![tree vs line](figures/tree_vs_line.png)

## The idea: strike twice, like lightning

1. **Strike A, mapping.** One short job (8 circuits) measures the chip as it is
   *now*: readout error of all 156 qubits, and a Bell pair on every one of the
   176 couplers, run in 3 parallel layers (Z and X basis). Published
   calibration can be hours old; qubits drift and some fail during the day.
2. **Strike B, energy.** Starting from the best root qubit, the GHZ state grows
   layer by layer over good qubits and good couplers only. In each layer every
   entangled qubit may pass entanglement to one new neighbour, so the state
   spreads in several directions at once. A 28-qubit tree needs 10 two-qubit
   layers; the best line needs 14.

Both layouts run in the same job, with readout-calibration circuits and
dynamical decoupling (XpXm), so the comparison is direct. Strike B also ends
with a second full map, which shows how much the chip changed between strikes.

## Results, ibm_fez, 17 December 2026

| GHZ | Layout | 2q layers | F raw, run 1 | F raw, run 2 | F mitigated, run 1 | F mitigated, run 2 |
| --- | --- | --- | --- | --- | --- | --- |
| 20 | tree | 7 | 0.567 ± 0.004 | 0.562 ± 0.005 | 0.770 ± 0.005 | 0.761 ± 0.005 |
| 20 | line | 10 | 0.515 ± 0.004 | 0.521 ± 0.004 | 0.669 ± 0.005 | 0.674 ± 0.005 |
| 24 | tree | 8 | 0.499 ± 0.004 | 0.499 ± 0.004 | 0.715 ± 0.005 | 0.720 ± 0.005 |
| 24 | line | 12 | 0.452 ± 0.004 | 0.439 ± 0.004 | 0.650 ± 0.006 | 0.618 ± 0.005 |
| 28 | tree | 10 | 0.435 ± 0.004 | 0.425 ± 0.004 | 0.640 ± 0.006 | 0.619 ± 0.006 |
| 28 | line | 14 | 0.367 ± 0.004 | 0.379 ± 0.004 | 0.559 ± 0.006 | 0.595 ± 0.006 |

Errors are bootstrap standard deviations over shots (100 resamples).
Mitigated = tensored readout mitigation using all-|0⟩ and all-|1⟩ calibration
circuits on the same qubits, in the same job.

| Run | Mapping job (A) | GHZ job (B) |
| --- | --- | --- |
| 1 | `dchui9kf4m3s73cch2s0` | `dchuifkf4m3s73cch330` |
| 2 | `dchunfm3bgfs73dmogk0` | `dchunt4s3rfc73b8nvg0` |

Smaller GHZ states, line layout, same day (job `dchtsf1kg2os73ein250`):
GHZ-6 0.870 raw / 0.952 mitigated, GHZ-8 0.786 / 0.882, GHZ-12 0.660 / 0.828.

### Drift between the two strikes (run 2)

- Qubits with readout error above 8% at strike A: 3, 65, 72, 83, 102, 113, 148, 149. The same set at strike B.
- Only 3 of 156 qubits changed readout error by more than 1 percentage point; none of the GHZ qubits went bad.
- The fresh map did differ from the published calibration of a few hours earlier: q65 had failed, and q25, q41 and q81 had recovered.

Conclusion so far: within minutes the chip is stable; what a fresh map fixes is
calibration data that is hours old.

## Earlier data: ibm_marrakesh, 13 November 2026

Seven GHZ jobs, each followed by an M3 readout-calibration job. One qubit
(q118) showed readout error between 10% and 40% across the day. Runs without
it: GHZ-16 0.500 raw / 0.694 mitigated (`dbrg1vgk09pc73auvadg`), GHZ-20
0.441 / 0.665 (`dbrg3nmjjaos73aj0heg`). Full list in
`data/marrakesh_2026-11-13/`. `ibm_marrakesh` has since been retired; job
results remain downloadable.

## Why this metric

The size of a GHZ state with genuine multipartite entanglement is one of
the indicators the EU Quantum Flagship uses to track hardware progress. It is
a whole-device test: one weak qubit or coupler on the path pulls the result
down. Measuring it with a map taken minutes before the run shows how much of
the gap between published calibration and real performance comes from drift
and from where the state is placed on the chip.

The sizes here (fidelity above 0.5 up to 20 qubits raw and up to 28 qubits
after readout mitigation) are not records. Larger GHZ states have been reported on
IBM and other hardware. The point is a cheap, repeatable placement method
that anyone with an open-plan account can run and check.

## How fidelity is measured

F = (P(0…0) + P(1…1)) / 2 + C / 2. P comes from one circuit measured in Z.
C is the amplitude of the cos(Nφ) component of the parity ⟨Z⊗…⊗Z⟩ after
R(π/2, φ) on every qubit, scanned over 2N+2 phases (4N for the November data).

## Reproduce

```
pip install -r requirements.txt
python -c "from qiskit_ibm_runtime import QiskitRuntimeService as S; S.save_account(channel='ibm_quantum_platform', token='YOUR_TOKEN')"
python scripts/piorun_auto.py
```

`piorun_auto.py` runs strike A and B without questions and uses about 2–3
resource units. `piorun_interactive.py` asks before each job.

| Script | What it does |
| --- | --- |
| `scripts/piorun_auto.py` | Strike A + B, tree vs line, drift report |
| `scripts/piorun_interactive.py` | Same, asks before each job |
| `scripts/ghz_line_best_chain.py` | Best chain from published calibration, quality levels, error bars |
| `scripts/ghz_small_with_calibration.py` | GHZ-6/8/12 with calibration in the same job |
| `scripts/m3_mitigation_marrakesh.py` | Re-analysis of the November jobs with their M3 calibration jobs |

## Limits

- Readout mitigation corrects measurement errors only, not gate errors.
- Tree layouts for GHZ are known in the literature; this repository is an
  independent, reproducible measurement of the gain on current IBM Heron
  hardware with a fresh pre-run map.
- Two runs on one day on one machine. Repeats over weeks are planned.

## Author

Michał Zazuniuk, MSc Eng., Poland. 14 years commissioning and troubleshooting
industrial machines; self-taught in quantum computing since 2024.
