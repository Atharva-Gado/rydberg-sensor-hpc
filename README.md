# Parallel Simulation and Optimization of Rydberg Sensor Cells

EMA 759 course project investigating glass vapor-cell geometries for Rydberg quantum sensors using **openEMS** and **CHTC**.

## Objective

Develop an automated simulation workflow to evaluate geometry variations and identify designs that improve sensor performance.

## Approach

- Parameterize cell geometries and run electromagnetic simulations in openEMS.
- Execute independent simulations concurrently on CHTC.
- Use dynamic scheduling to launch new simulations as resources become available.
- Apply adaptive search to select new designs using completed simulation results.
- Compare predefined and adaptive searches under matched simulation and resource budgets.

Performance will be evaluated through design quality, simulation throughput, and total execution time.

## Reference Design

Based on a silicon photonic crystal receiver for Rydberg RF sensing at 37.4 GHz ([Nature Communications Engineering, 2025](https://www.nature.com/articles/s44172-025-00408-3)).

- **Baseline:** triangular hole lattice with a central slot waveguide; lattice constant 2 mm, hole diameter 1 mm, slot width 0.5 mm, silicon thickness 1.5 mm (ε_r ≈ 11.7), 0.5 mm borosilicate windows.
- **Design variables:** diameter and position of holes near the slot, rows bordering the channel, and the input coupler / slow-wave transition profile.
- **Objective:** maximize the optically weighted, volume-averaged |E_y|² in a fixed sensing region, normalized to a reference field and reported in dB.
- **Uniformity:** tracked alongside gain to map the gain–uniformity tradeoff.

## Research Background

Based on the existing [Biehler Research project](https://github.com/JMillin/Biehler-Research).

## Team

- Atharva Gado
- Nick Nachtmann
- Chenchen Wang
- Don Lee