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

The target device is a silicon photonic crystal receiver for Rydberg-atom RF sensing at 37.4 GHz, which concentrates the microwave field in a slot waveguide to strengthen coupling to the atoms ([Nature Communications Engineering, 2025](https://www.nature.com/articles/s44172-025-00408-3)).

- Baseline geometry: triangular hole lattice (a = 2 mm, d = 1 mm) in 1.5 mm silicon (ε_r ≈ 11.7, assumed) with a 0.5 mm central slot, an 18 mm input taper, a 10-cell slow-wave transition, and 0.5 mm borosilicate windows on both faces.
- Design variables: diameters and in-plane positions of holes near the slot, placement of the rows bordering the channel, and the coupler / slow-wave transition profile. Slot width, thickness, windows, and footprint stay fixed in the first round.
- Objective: maximize the Gaussian-weighted, volume-averaged |E_y|² over a fixed sensing region, normalized to a reference field and reported in dB.
- Uniformity: tracked as a second objective to map the gain–uniformity tradeoff before setting a uniformity constraint.

## Research Background

Based on the existing [Biehler Research project](https://github.com/JMillin/Biehler-Research).

## Team

- Atharva Gado
- Nick Nachtmann
- Chenchen Wang
- Don Lee
