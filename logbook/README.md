# logbook

How the bridge came to be, and how far it can be trusted. Written down in order, including what went wrong.

- **[building-it.md](building-it.md)**: the build log, from an empty folder to a reviewed bridge. It covers reading a Windows program's windows from Linux, the safety model, the first runs with only the adapter, and the passes that taught the bridge to wait on the car instead of on itself.
- **[in-the-car.md](in-the-car.md)**: the read-only session in the A6, problem by problem. A gateway that stopped answering, a VIN that slipped through to the agent, a button the bridge pressed before VCDS had enabled it. Each one is listed with its evidence, its cause and the test written before the fix. Other files cite its sections as *a3 §N*.
- **[windows-live.md](windows-live.md)**: Windows 11 with VCDS 26.3.0 and 26.9.0 in the Passat. What ran and how long it took, why the car first did not answer (battery, interface firmware against VCDS version, a stuck bus), the eleven Windows-only bugs it turned up, and what the bridge says when the daemon, VCDS or the HEX-V2 goes away.
- **[what-is-proven.md](what-is-proven.md)**: every function, and whether it has run against the car, against real VCDS with no car, or only on the simulator. Nothing in it claims more than its evidence.
- **[todo.md](todo.md)**: what is left, beginner-friendliness first (no "are you a beginner?" question; the user always decides).

Alongside them:

- `img/`: screenshots, numbered in the order they were taken. Pictures of a terminal were rendered from captured output by [`../toolbox/termshot.py`](../toolbox/termshot.py), and the unedited text sits beside each one as a `.txt` file. The exception is `img/60`–`65` from Windows: those `.txt` files are shortened by hand and have VINs and serial numbers taken out, and `63` is a table of measured times rather than a transcript. Pictures of VCDS were captured by the bridge's own helper.
- `screens/`: control dumps of VCDS screens, as the helper sees them.
- `agent-runs/`: summaries of a real agent diagnosing each simulated car in [`../garage/simulated-cars/`](../garage/simulated-cars/). Full transcripts stay on the laptop.
