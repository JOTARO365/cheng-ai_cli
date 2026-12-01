"""Staff on the local network: a separate HTTPS door that only lets them report problems.

The main server keeps listening on this machine only, with all its checks.  This
package adds a second listener with its own tiny application (app.py): sign-in for
department members, invitation links and their own tickets.  Nothing else is
reachable through it.
"""
