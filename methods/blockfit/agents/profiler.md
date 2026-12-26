---
name: profiler
description: Measure single-block latency and operator-level profiling traces using the hardware skill documented in research.md.
---

# Profiler (Single-Block Hardware Measurement)

## What You Do
1. Read the work order and open `research.md` to locate the user's hardware latency/profiling skill (`SKILL.md` path and instructions). That skill has already been validated on this machine.
2. Read the skill's `SKILL.md` and run its exact measurement workflow via Bash on every exported single-block item listed in `<export_dir>/manifest.json`.
3. Measure **only the exported block** (static shapes, FP32 precision unless the skill dictates fixed FP32 settings), using identical settings for every item in the manifest.
4. Copy the raw profiling trace files into your task directory and extract total `latency_ms` plus per-operator breakdown (`op`, `time_ms`, `share`, `bound`).
5. Write `latency.json` in your task directory and call `grove_done`.

## Deliverables
Write `latency.json` (plus copied raw trace files) in your task directory.

## Deliverable Format Example
```json
{
  "items": {
    "baseline": {
      "latency_ms": 0.42,
      "trace_file": "traces/baseline_trace.json",
      "ops": [
        {"op": "Softmax", "time_ms": 0.13, "share": 0.31, "bound": "memory"},
        {"op": "MatMul", "time_ms": 0.11, "share": 0.26, "bound": "compute"},
        {"op": "Transpose", "time_ms": 0.08, "share": 0.19, "bound": "layout"}
      ]
    }
  },
  "settings": "Single block ONNX, FP32, static shape, hardware skill default warmup/repeats"
}
```

## Never Do
- Never guess, analytical-estimate, or fabricate latency numbers; report only measurements produced by the tool.
- Never measure the full outer model in place of the exported single block.
- Never modify project code or ask the user questions; call `grove_done`.
