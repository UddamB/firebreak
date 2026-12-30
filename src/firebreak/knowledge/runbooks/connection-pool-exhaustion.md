# Connection pool exhaustion

Symptoms: latency jumps in a step while CPU stays flat. Logs show "Connection is not available, request timed out". The pool in-use gauge sits at 100%. The database itself looks idle.

Check first whether the pool got smaller or queries got slower. If database query latency is flat, the pool changed. Look for deploys that touch pool size, client library or timeouts.

Fix: roll back the change that shrank the pool. Scaling out adds pools and buys partial relief, at the cost of more database connections. Restarting only clears the queue for a few minutes.
