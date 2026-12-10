#!/usr/bin/env python3
# What it does: Crops reference regions (armour, hair profile) out of the producer's reference sheet.
# Used by: Selene
# Origin: real script, as run on the box; paths generalised. Work in progress: not packaged for one-command reuse (inputs are the generation outputs, which are not in this repo).

from PIL import Image
D="bot-army/generator-runs/2026-12-07-imagine-take"
im=Image.open(D+"/leo-ref-armor-and-hair-profile.png").convert("RGB")
im.crop((172,380,582,632)).save(D+"/ref-olaris-armor-crop.png")
im.crop((1188,162,1688,1030)).save(D+"/ref-madeline-left-profile-hair-crop.png")
