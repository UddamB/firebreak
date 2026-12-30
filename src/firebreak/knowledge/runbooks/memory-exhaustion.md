# Memory exhaustion and OOMKilled crash loops

Symptoms: memory climbs in a sawtooth, GC pauses lengthen, containers exit with code 137 (OOMKilled), and OutOfMemoryError: Java heap space appears in logs.

A sawtooth with flat traffic means something is accumulating. Look for a new in-process cache, an unbounded queue, or a feature flag that moved state into the heap. Check flag ramps as well as deploys: flags change behaviour without a release.

Fix: remove the source of growth. A restart resets the clock and the graph looks healthy for a few minutes, so never close the incident on a restart alone.
