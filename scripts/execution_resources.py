"""Validate CPU requests for Slurm allocations or explicit local execution."""

import os


def validate_resources(mode, threads, cpu_budget=None):
    if type(threads) is not int or threads < 1:
        raise ValueError("Threads must be a positive integer.")
    if cpu_budget is not None and (type(cpu_budget) is not int or cpu_budget < 1):
        raise ValueError("CPU budget must be a positive integer.")
    if mode == "slurm":
        if not os.environ.get("SLURM_JOB_ID"):
            raise ValueError("Run inside a Slurm allocation or select --execution-mode local.")
        available = int(os.environ.get("SLURM_CPUS_PER_TASK", "0"))
    elif mode == "local":
        if os.environ.get("SLURM_JOB_ID"):
            raise ValueError("Use Slurm execution mode inside a Slurm allocation.")
        available = (len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity")
                     else os.cpu_count() or 1)
    else:
        raise ValueError(f"Unknown execution mode: {mode}")
    if cpu_budget is not None:
        available = min(available, cpu_budget)
    if threads > available:
        raise ValueError(f"Requested {threads} threads but only {available} CPUs are available.")
    return available
