"""Webcam perception: camera, landmarks, features, timing and reliability.

Everything here except ``camera.OpenCVCamera`` and ``landmarks.MediaPipeFaceLandmarker``
is plain Python and numpy, so it runs in tests without a webcam, a model file or Qt.
Perception only measures. It does not interpret what the measurements mean for
the user, and it never identifies people or estimates emotions.
"""
