# GAIA Voice System

GAIA has a synthetic profile, safety checks, a typed fallback and optional
English speech synthesis through the installed FFmpeg Flite filter. Check
`gaia local status` or `/voice/status` before requesting speech. A synthetic
profile ID is not a unique trained voice; the diagnostic tone is not speech.

Piper, Coqui, Whisper-compatible recognition, wake word, microphone and
full-duplex session modules are interfaces, not working capture/recognition
providers. Neither cloud speech nor biometric or profile export is enabled.
See [local workflows](local-multimodal.md) for CLI/API examples and limits.
