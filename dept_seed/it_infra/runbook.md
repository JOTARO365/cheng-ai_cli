# Runbook: infrastructure (sample)

## Backup failed
Check the last good run with the backup tool. If it is older than 26 hours, open a ticket and propose a manual run. Do not delete old copies.

## Certificate close to expiry
A certificate with fewer than 21 days left is a ticket for the owner of the service. Renewing is a change: propose it.

## Disk above 85 percent
Find what grew with the capacity report. Propose clearing old logs of that server only after a person has looked at them.

## DNS name does not answer
Compare the name with the register of devices. A name that is not on the register is a finding for the audit, not something to fix here.
