"""Offline table-tennis audio candidate generation and soft RANSAC fusion."""
from .inference import AudioImpactSystem
from .sampler import sample_contact_time
__all__=['AudioImpactSystem','sample_contact_time']
