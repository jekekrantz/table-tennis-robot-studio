"""Small learned-frequency-mixing temporal CNN; exactly compatible with supplied weights."""
import numpy as np
import torch
from torch import nn
from scipy import signal
from .features import SR
NFFT=512;HOP=192;NBINS=257;FRAMES=32
class LearnedFilterbank(nn.Module):
    def __init__(self,bands=16,width=24):
        super().__init__()
        self.filterbank=nn.Conv1d(NBINS,bands,kernel_size=1,bias=True)
        self.temporal=nn.Sequential(
            nn.Conv1d(bands,width,5,padding=2),nn.GELU(),
            nn.Conv1d(width,width,5,padding=4,dilation=2,groups=width),nn.GELU(),
            nn.Conv1d(width,width,1),nn.GELU(),
            nn.Conv1d(width,width,5,padding=8,dilation=4,groups=width),nn.GELU())
        self.head=nn.Sequential(nn.Linear(width*2+2,width),nn.GELU(),nn.Dropout(.12),nn.Linear(width,1))
    def forward(self,sp,extra=None):
        if extra is None:extra=torch.zeros((len(sp),2),dtype=sp.dtype,device=sp.device)
        z=self.temporal(self.filterbank(sp))
        return self.head(torch.cat([z.mean(-1),z.amax(-1),extra],dim=1)).squeeze(-1)

def stft_spectrogram(wav):
    """Return the normalized STFT used by candidate patches."""
    _,tt,z=signal.stft(wav,fs=SR,window='hann',nperseg=NFFT,noverlap=NFFT-HOP,nfft=NFFT,boundary='zeros',padded=True)
    amp=np.abs(z).astype('float32')
    spec=np.log1p(amp*1e4)
    med=np.median(spec,axis=0,keepdims=True)
    return np.clip((spec-med)*.8,-4,4)

def stft_patches_from_spectrogram(spec,times):
    """Extract event-centered patches from a precomputed normalized STFT."""
    if not len(times):return np.zeros((0,NBINS,FRAMES),dtype='float32')
    result=np.zeros((len(times),NBINS,FRAMES),dtype='float32')
    for j,ms in enumerate(times):
        k=int(round(ms/4.));a=k-8;b=a+FRAMES;l=max(a,0);r=min(b,spec.shape[1])
        if r>l:result[j,:,l-a:r-a]=spec[:,l:r]
    return result

def stft_patch(wav,times):
    """Shared FFT for all candidate patches. Window includes pre/post event audio."""
    if not len(times):return np.zeros((0,NBINS,FRAMES),dtype='float32')
    return stft_patches_from_spectrogram(stft_spectrogram(wav),times)
