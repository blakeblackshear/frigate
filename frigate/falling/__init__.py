"""Dedicated falling object analysis.

This package intentionally does not use an object detector or the regular
motion detector. Falling object cameras use their own frame analysis state
because their targets are small, fast, and do not have a stable class label.
"""
