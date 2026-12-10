#!/usr/bin/env python3
# What it does: Frame loading, labelling and diff helpers for the roll E QC.
# Used by: Vesper, 2026-12-07
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).
from lib import *
import pickle,sys
E,D,R9=pickle.load(open('frames.pkl','rb'))
S0=Image.open('bot-army/generator-runs/2026-12-07-imagine-take/B-start-frame-0.0s-leo-frame0.png').convert('RGB')
print('start',S0.size)
