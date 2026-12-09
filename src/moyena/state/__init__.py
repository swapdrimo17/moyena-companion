"""Human-state estimation (Phase 3). No Qt imports anywhere in this package.

Layers, each depending only on the ones above it:

1. Raw observations: ``PerceptionObservation`` (camera), ``ActivitySample`` and
   ``SystemEvent`` (non-camera, see ``activity``).
2. Temporal evidence: ``evidence.EvidenceAggregator`` (15 s, 60 s, 5 min).
3. Personal baseline: ``baseline.PersonalBaseline`` (in memory only).
4. State estimation: ``estimation`` (presence, activity, fatigue evidence).
5. Behaviour decisions: ``policy.BehaviourPolicy``.

``engine.HumanStateEngine`` wires 1-5 together. Rendering (layer 6) lives in
``moyena.character`` and ``moyena.ui``.
"""
