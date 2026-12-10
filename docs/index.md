# Leash: provably safe AI on QNX 8.0

A neural network drives a robot arm on QNX 8.0. Leash proves from the kernel trace that nothing the AI does can make
a safety thread miss its deadline, attacks that proof with a timing fuzzer, and writes the timing safety case.

- [Timing safety case](safety-case.html) (generated from QNX kernel traces)
- [Source and how to run it](https://github.com/ItzAditya43/leash)
- Trace engine: [Jitterbug](https://github.com/ItzAditya43/jitterbug)
