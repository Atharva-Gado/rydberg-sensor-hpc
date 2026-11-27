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

## Research Background

Based on the existing [Biehler Research project](https://github.com/JMillin/Biehler-Research).

## Team

- Atharva Gado
- Nick Nachtmann
- Chenchen Wang
- Don Lee