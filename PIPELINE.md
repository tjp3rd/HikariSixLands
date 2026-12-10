# 30Tics Production Pipeline — Grok Build Agent System

## Purpose

Video and image generation frequently produce results that are excellent except for one deal-breaker element. Traditional workflows require regenerating the entire asset. This pipeline is designed to extract and recombine the strongest elements across multiple generations so high-quality images and scenes can be assembled without restarting from zero.

## Video Process

1. **Prompt Generation & Refinement**
   - Agents analyze the shot requirements (emotion, lighting, character consistency, camera, motion).
   - Multiple prompt variants are produced and scored.
   - Agents retain and refine what works based on prior results.

2. **Multi-Generation**
   - Several generations are run from the strongest prompts.

3. **Key Frame Extraction**
   - The system identifies the highest-quality still frames from the best generations.
   - Frames are selected specifically for the elements that failed in other takes.

4. **Reconstruction**
   - Selected key frames are used as the foundation to rebuild the scene.
   - The result preserves the strongest aspects of multiple generations while avoiding the individual failure points.

## Image Process

An image generation agent works in tandem with the video pipeline. It is used for character sheets (characters, 360° backgrounds, and items) as well as any other required image.

1. **Prompt Streamlining**
   - Agents refine the prompt to the highest quality.

2. **Five-Image Generation**
   - Five images are generated from the best prompt.

3. **Best-Parts Extraction**
   - The strongest elements from each of the five images are identified.

4. **Final Image Generation**
   - A final image is produced using the best parts from all five.

The image and video agents communicate so that strong stills move directly into video generation when relevant.

**Lore Protection Agent:** Once a piece is selected for use, the Lore Protection Agent checks it against the story’s canon for contradictions, accidental new lore, and reveals that come too early. A separate verifier agent then double-checks the review before anything is released.

## Music Video Process

Music video creation is integrated into the same pipeline. Images are uploaded for use in music video generation and lip-sync duties as needed. An agent generates and reviews prompts to develop the strongest version, following the same refinement process used for video and image. The music video process works in tandem with the image and video agents so all creative elements of Hikari Six Lands remain interconnected and move seamlessly between formats.

## Observed Benefits

- Significant reduction in wasted generations on difficult shots
- Potential time savings of up to 70% on complex scenes
- Agents improve over time as they accumulate data on what succeeds and fails for specific visual and emotional requirements. Because they start empty, this also allows the pipeline to work with any style and customize to an individual artist’s needs and creative personality.

## Current Test Case

The video pipeline is being tested on the blindfold removal scene, the final piece of the Episode 1 cold open. The full cold open is already assembled (editing, music, sound design, and voice-over complete). The image agent is being tested on character sheets and supporting assets.

## Integration with Broader Production

The pipeline is intended to become a standard part of Episode 1 and subsequent episode production. It is being built inside Grok Build so the agents can operate directly on the generation and review workflow.

Supporting techniques used with Grok Imagine include modeling characters in Character Creator 4 (3D) then refining them in Grok Imagine for final 2D character sheets, dedicated 360° background character sheets to maintain spatial consistency, and character sheets for key props when needed. Grok is also used for audio cleanup (clicks, pops, etc.).

The production pipeline and Fan Agent tools will be open source.