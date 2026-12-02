"""The signed channel between the control plane and the doers that hold credentials (T-63 / SEC-3).

Windows only for now (owner, 2026-12-03): the channel is a named pipe on this computer, so nothing
listens on the network.  See docs/EXECUTORS.md.
"""
