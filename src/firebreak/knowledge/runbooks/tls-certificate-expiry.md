# TLS and mTLS certificate expiry

Symptoms: an abrupt step in errors, often on the hour or at midnight. Logs show "x509: certificate has expired or is not yet valid" or "TLS handshake error". The callee receives fewer requests and looks healthy.

Check the certificate inventory for the callee, including failed auto-renewals. Nearby deploys are usually a coincidence.

Fix: issue and rotate the certificate. Rolling back the caller does nothing.
