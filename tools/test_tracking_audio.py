import unittest
import numpy as np
from tools.associate_tracking_audio import select_impact


class AudioAssociationTests(unittest.TestCase):
    def test_impulse_is_associated_in_clock_coordinates(self):
        rate=48000;t=np.arange(rate)/rate;pcm=np.zeros(rate)
        mask=abs(t-.5)<.002
        pcm[mask]=.03*np.sin(2*np.pi*2500*t[mask])*np.hanning(mask.sum())
        pcm[4000:4100]=.1*np.sin(np.arange(100)) # louder unrelated event, outside the search window
        event=select_impact(pcm,rate,-.025,.475)
        self.assertIsNotNone(event)
        self.assertLess(abs(event['arrivalVideoTimeSeconds']-.475),.003)
        self.assertGreater(event['snrSigma'],6)

    def test_missing_audio_is_not_fabricated(self):
        self.assertIsNone(select_impact(np.zeros(48000),48000,0,.5))


if __name__=='__main__':unittest.main()
