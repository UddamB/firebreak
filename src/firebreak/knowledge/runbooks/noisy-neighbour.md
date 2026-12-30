# Noisy neighbour on a shared datastore

Symptoms: latency ramps in a service whose own CPU and traffic are flat. A dependency shows saturated disk I/O, a full search thread pool queue or rejected execution.

Check scheduled jobs on the shared store: reindex, backfill, compaction, backup. Confirm the job started just before saturation did.

Fix: pause or throttle the job, then reschedule it off-peak. Scaling the datastore out helps partially and takes time to rebalance.
