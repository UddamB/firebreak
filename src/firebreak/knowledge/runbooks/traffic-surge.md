# Traffic surge

Symptoms: request rate rises sharply and CPU rises with it across all instances. Latency follows load.

If request rate is up only modestly and CPU is flat, traffic is not the cause. Compare the start of the traffic change with the start of the symptoms.

Fix: scale out, then shed or rate-limit low-priority traffic.
