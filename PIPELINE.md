# 30Tics Production Pipeline — Grok Build Agent System

## Purpose

Video and image generation frequently produce results that are excellent except for one deal-breaker element. Traditional workflows require regenerating the entire asset. This pipeline is designed to make and approve the stills first, then produce the scene as one generation driven by those approved stills, so high-quality images and scenes can be assembled without restarting from zero.

## Video Process

1. **Stills First (Source Material Only)**
   - The stills are made before any video. For every new scene, the creator uploads the source images (for example the starting image, character sheets, and reference panels) and the instructions that come with them. The files are filed unchanged in that scene's own folder, and the instructions are saved word for word beside them. The image reviewer reads those images and instructions first and asks clarifying questions; the answers are saved with the instructions, and only then are the stills built.
   - New stills and still fixes are made only from that uploaded source material and those instructions, never from old takes, rolled frames, or anything else. Each still records its sources, and a code gate refuses any still whose sources are not on the approved source list.
   - Every still in the scene's sequence is reviewed and approved, including an anatomy check, and the approval is recorded against the still's file hash before any manifest is built and before any video is rolled. No still is dropped, excluded, or left out to save time, and a failed still is fixed. A code gate refuses any roll until every still in the sequence is included, approved, and unchanged since its approval.
   - Anatomy check: every visible body part on both characters connects naturally to the body; parts may be hidden behind someone or something, but nothing is cut off, floating, stubbed or missing where it should show.
   - Stills stay at 480p until the final set passes, then are upconverted to 720p.

2. **Prompt Generation & Refinement**
   - Once the stills are approved, agents analyze the shot requirements (emotion, lighting, character consistency, camera, motion).
   - Multiple prompt variants are produced and scored.
   - Agents retain and refine what works based on prior results.
   - Prompts are built by code script from structured scene, canon, and rules files. Agents change the script inputs, never the prompt text by hand.

3. **Reconstruction**
   - The approved stills are used as the foundation to rebuild the scene.
   - The result follows the approved stills in sequence, so a single broken element does not ruin the scene.
   - The final video is one generation of the full scene, driven by all of the sequenced stills: the first frame and the last frame are pinned, and the remaining stills are supplied as up to 14 ordered reference images. The text prompt walks the stills in order and only fills the gaps between them. The scene is not assembled from spliced segments.
   - Retries are capped (two fix rounds per still, and up to three rolls per generation, then escalate); after that the method changes (denser keyframes, a different model, or a pure stills sequence) instead of rewording the prompt.

## Image Process

An image generation agent works in tandem with the video pipeline. It is used for character sheets (characters, 360° backgrounds, and items) as well as any other required image.

1. **Prompt Streamlining**
   - Agents refine the prompt to the highest quality by adjusting the script inputs; the prompt itself is built by code script.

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

The video pipeline is being tested on the blindfold removal scene, the final piece of the Episode 1 cold open. The full cold open is already assembled (editing, music, sound design, and voice-over complete). The image agent is being tested on character sheets and supporting assets. The technical lead agent runs the pipeline, and the video generator agent focuses on the final video. The video flow is now stills first, with five key stills per five-second section made and reviewed for what works and why before any video is rolled, and the final video is one generation driven by all of the sequenced stills.

## Integration with Broader Production

The pipeline is intended to become a standard part of Episode 1 and subsequent episode production. It is being built inside Grok Build so the agents can operate directly on the generation and review workflow. The system is headless, with no UI: the interface is whatever language model the creator works with, and the code is being built to run without the series’ lore. The standard it is driving toward is an episode of up to 30 minutes, ready to ship in 2 weeks.

Supporting techniques used with Grok Imagine include modeling characters in Character Creator 4 (3D) then refining them in Grok Imagine for final 2D character sheets, dedicated 360° background character sheets to maintain spatial consistency, and character sheets for key props when needed. Grok is also used for audio cleanup (clicks, pops, etc.).

The production pipeline and Fan Agent tools will be open source.