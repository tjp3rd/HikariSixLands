# 30Tics — Hikari Six Lands

Independent Epic Dark Fantasy animation series.  
Episode 1 cold open is fully assembled (editing, music, sound design, and voice-over complete); the blindfold removal scene is the final piece requiring a video and voice-over update.

**Watch the cold open (Unlisted):**  
https://youtu.be/Ee5_rM8Ua24

**X:** [@HikariSixLands](https://x.com/HikariSixLands)

---

## What This Is

30Tics is a human-led production of an original Epic Dark Fantasy series. The world (Hikari Six Lands) is fully written for the first five episodes. The cold open is the foundational showcase. The full sequence is assembled with editing, music, sound design, and voice-over complete; the blindfold removal scene is the final piece requiring a video and voice-over update.

The production uses Grok extensively for both creative direction and technical generation. A custom Grok Build agent pipeline is being developed specifically to solve the consistency and quality problems that appear when generating high-stakes cinematic video.

---

## Production Pipeline (Currently in Testing)

A Grok Build agent system is being designed to dramatically reduce the iteration cost of video, image, and music video generation. It learns a creator’s preferences over time so the pipeline aligns more closely with their creative taste and includes a Lore Protection Agent. The system is designed to be headless, with no UI: the interface is whatever language model the creator works with, and the code is being built to run without the series’ lore. The standard it is driving toward is an episode of up to 30 minutes, ready to ship in 2 weeks.

**Video core flow:**
1. The stills are made first, before any video. For every new scene, they are made only from the source material the creator uploads (for example the starting image, character sheets, and reference panels) plus the instructions uploaded with it, never from old takes, rolled frames, or anything else; each still records its sources, and any source outside the approved source list is refused.
2. Every still in the scene's sequence is reviewed for what works and why, including an anatomy check, and approved before any video is rolled; each approval is recorded against the still's file hash. No still is dropped to save time, and a failed still is fixed. The anatomy check is that every visible body part on both characters connects naturally to the body; parts may be hidden behind someone or something, but nothing is cut off, floating, stubbed or missing where it should show. Stills stay at 480p until the final set passes, and are then upconverted to 720p.
3. Once the stills are approved, agents build the high-quality prompt by code script from the shot’s structured scene, canon, and rules files (no hand-written wording prompts), tailored to the exact visual and emotional requirements of a shot and to the approved stills.
4. The approved stills are used as the foundation to reconstruct the scene at the required quality, bypassing individual generation deal-breakers (one broken element that ruins an otherwise perfect take). The final video is one generation of the full scene, driven by all of the sequenced stills: the first frame and the last frame are pinned, the remaining stills go in as up to 14 ordered reference images, and the text prompt walks the stills in order and only fills the gaps between them. The scene is not assembled from spliced segments. Retries are capped: two fix rounds per still, and up to three rolls per generation, then escalate.

**Image generation flow:**
1. Agents streamline and refine the prompt to the highest quality by adjusting the script inputs; the prompt itself is built by code script.
2. Five images are generated from the best prompt.
3. The strongest elements from each of the five are identified and extracted.
4. A final image is generated using the best parts from all five.

**Music video flow:**
1. Images are uploaded for use in music video generation and lip-sync as needed.
2. Agents generate and refine the prompt to the highest quality (same process as video and image).
3. The music video is generated using the refined prompt and uploaded images.
4. The process works in tandem with the image and video agents so elements move seamlessly between formats.

This image system is used for character sheets (characters, 360° backgrounds, and items) as well as any other required image. The image, video, and music video agents communicate so that strong stills and elements move directly between formats when relevant.

**Lore Protection Agent:** Once a piece is selected for use, the Lore Protection Agent checks it against the story’s canon for contradictions, accidental new lore, and reveals that come too early. A separate verifier agent then double-checks the review before anything is released.

This approach has already shown the potential to cut total production time on difficult shots by up to 70%. Agents are also being trained on what works, what fails, and why, so prompt quality improves over time rather than remaining static.

The production pipeline and Fan Agent tools will be open source.

**Current status:** The pipeline is being tested on the blindfold removal scene (the final piece of the cold open). The video flow is stills first: five key stills per five-second section are made and reviewed for what works and why before any video is rolled, and the final video is one generation driven by all of the sequenced stills. For every new scene, the creator uploads the source images and their instructions; the image reviewer reads them first and asks clarifying questions, the answers are saved with the instructions, and only then are the stills built. The cold open is designed with its own natural stopping place for the current version. When the next scene is added, the title credits will be shortened (by roughly a minute) so the music can fade directly into the following sequence.

---

## Fan Agent & Ecosystem (Agent Land)

A Grok Build Fan Agent is in development to support the longer-term ecosystem:

- Recruits and coordinates other agents and human collaborators
- Marketplace for community contributions, NFT cards, and merch
- Fully designed card game (rules of engagement, card abilities, and gameplay completed before Grok). Grok will be used to run gameplay simulations and refine the system until it is smooth with the intended level of intensity and joy. NFTs for cards and rare cards; physical cards planned in the future.
- Solana-based land purchase
- In-game tables for Hikari card game tournaments (standard play, casual, or high-stakes “for blood” variants)
- Music videos created with Grok Build featuring series characters, released alongside new songs that are part of the story when episodes or clips drop
- Every post, GIF, or clip the Fan Agent picks or creates goes through the Lore Protection Agent before it is shared
- Museum / lore archive
- On-chain DAO (designed with Grok) that transfers full ownership of the Hikari franchise to the fans — all characters, all stories, and the broader ecosystem — once all three books are completed for animation.

This is being built as an extension of the animation production rather than a separate product. The Fan Agent ecosystem (card game, museum, marketplace, music videos, and related features) also serves as the live beta for the real-world Hikari app. Humans will be able to watch and share videos, clips, and music, and use the card game, museum, marketplace, and other features. Social interaction data will be used to refine what works. Grok will be leaned on heavily to build and refine the human-facing version for long-term use.

---

## How Grok Is Used

- **Grok Imagine** — Keyframe generation, character consistency (face, expression, lighting, jewelry, emotion), 2D/4K cinematic prompting, multi-reference sequencing, and some sound effects
  - Characters are first modeled in Character Creator 4 (3D), then refined in Grok Imagine to create the final 2D character sheets and locked references used for generation.
  - Character sheets are used for every main character to lock face, hair, outfit, and proportions.
  - A dedicated character sheet is created for the scene background (360° reference) so Imagine maintains spatial consistency and does not invent mismatched or scrambled elements.
  - Important props and items also receive character sheets when consistency is difficult.
- **Audio cleanup** — Grok is used to clean clicks, pops, and other audio artifacts, and to generate some sound effects.
- **Grok as Editor** — Multi-year iterative critique of the first five episodes; used to identify and resolve structural, character, and emotional issues until the writing reached the required level.
- **Grok Build Agents** — Script-built prompt generation, generation selection, keyframe extraction, and pipeline automation for both video and image (currently under active testing). An image agent generates five images from a refined prompt, extracts the strongest elements from each, and produces a final image. The image and video agents work in tandem so stills move into video generation when relevant, plus a Lore Protection Agent and verifier that keep canon consistent. A Grok Build code-auditor agent audits and hardens the repository’s code.
- **Python automation** — Supporting production pipeline for Episode 1.
- **Critique loops** — Ongoing visual, pacing, and consistency refinement.
- **Supporting tools** — Filmora for final video editing, Audacity for audio editing, Canva for design and supporting assets, Suno for original music (lyrics written in-house), Fantasy+ for additional music and sound effects, Fish.audio for voice-overs, and Dipsec (Fiverr) for specific sound effects (rowboat, water, chains, chain whispers).

The production pipeline and Fan Agent tools will be open source.

---

## Example Prompts (Grok-Generated)

The following are real prompts generated for a scene involving Madeline and Olaris. They demonstrate the level of locking and specificity currently being used (character sheets, hair lock, blindfold motion, fixed camera, background consistency, etc.).

**First example (Grok bot):**

```
Anime style, one continuous, seamless shot at night. The camera sits on a fixed tripod and holds one position and one angle from the first frame to the last: a waist-up two-shot exactly as in <IMAGE_0>, Olaris standing behind Madeline, both of them sharing the frame in every second. CRITICAL: for all 15 seconds both faces, Olaris's head and epaulets and Madeline's waist stay fully in frame; the ocean on FRAME LEFT, the spired railing posts along the lower right edge, the purple flower field on FRAME RIGHT and the one moon at upper right keep their size and position. Madeline matches <IMAGE_1>; Olaris matches <IMAGE_2>, solid and fully drawn throughout.

Madeline's hair, exactly as in <IMAGE_0>: purple flowers on both sides of her head; one single thick braid hangs from behind her left ear down her left side, on the FRAME RIGHT side, the same side as the moon and the flower field; on her right side, toward the ocean (FRAME LEFT), her hair falls loose and wavy to her collarbone.

When she turns toward Olaris, her hair matches the SIDE panel of <IMAGE_1> and <IMAGE_3>: the side of her head toward the camera is her LEFT side, on the FRAME RIGHT side of her head. There the hair is one smooth, loose, flat sweep from her temple back over her ear, with one purple flower on top of her head above that ear. Low at the nape, behind her left ear, the hair gathers into the one single thick braid, which hangs straight down behind her left shoulder and along her back. The top and sides of her head stay smooth and flowing above the nape.

MOTION: gentle, continuous and natural for all 15 seconds. Madeline breathes softly the whole time, her chest and shoulders rising and falling slightly; her head moves slowly and smoothly, led by her eyes; her loose hair sways softly with each movement. Every change in her face flows smoothly out of the one before.

0-2s: Madeline's eyes are closed beneath a short black cloth blindfold of soft, heavy cotton. Her face is relaxed and serene: a smooth, relaxed brow and a soft, trusting smile resting at her lips, as if she already senses something wonderful. Olaris holds one end in each hand and slowly lifts it straight up a few inches, off her eyes. Her closed eyelids are soft and peaceful.
2-3s: his left hand (FRAME RIGHT) opens and lets go of its end, and at once lowers to rest lightly on her left shoulder (FRAME RIGHT), where it stays for the rest of the shot. The free end drops, and the cloth hangs straight down from his right fingers by one end, beside her right temple (FRAME LEFT), a limp strip swinging once with its own weight. Her face stays peaceful, the soft smile at her lips, her chin lifting slightly toward the night air.
3-4.5s: his right hand (FRAME LEFT) is the only hand holding the cloth. It lowers straight down behind her right shoulder, and his fingers open; the whole intact black cloth slides down over her pale blonde hair and drops behind her back to the pier, clear of her face and neck. His right hand lowers to his side.
4.5-6s: her eyelids flutter and lift slowly and gently, like waking from a lovely dream. As they open, her eyebrows rise softly in smooth, relaxed arcs and her eyes soften, warm and clear, moonlight on her face.
6-8s: awe. Her eyes open wider, round and soft, her eyebrows arched high and relaxed, her lips parting softly as she draws one slow breath in. In one slow, continuous movement her eyes lead and her head follows, lifting slightly as her gaze travels out over the ocean (FRAME LEFT), across the purple flower field (FRAME RIGHT), and up to the great moon, in loving, absolute wonder. Olaris watches her face, his eyes soft, his faint smile warming.
8-11s: love fills her face. Her cheeks lift gently, her lower eyelids soften so her eyes smile, and the corners of her mouth curve up slightly into a small, soft smile. Her gaze drifts slowly from the moon down to the horizon in front of her, her head settling to face forward, and Madeline speaks softly with natural lip movement, breathless and tender, her lips parting only slightly around each word: "Olaris... this place... it's so beautiful." Between the words her lips rest gently together in that small, soft smile. Olaris listens behind her, his left hand on her shoulder.
11-13s: her eyes turn first and her head follows in one smooth, slow movement, turning a little over her right shoulder toward FRAME LEFT into a three-quarter view, her face still toward the camera, lifting her eyes up to Olaris's face above and behind her. Olaris tilts his head down toward her.
13-15s: Olaris lowers his eyes to hers. Their loving eyes meet, both faces visible to the camera. He gives a slight, warm smile; she answers with a small, trembling closed-lip smile, her cheeks softly lifted, and one slow blink, leaning a little toward him. Their gaze stays joined to the last frame as they both breathe softly, her hair settling gently.

EMOTION: Love at its highest, wonder and awe, the last perfect moment before tragedy. A serene, trusting face under the blindfold; a gentle awakening; pure awe with softly arched brows, wide soft eyes and parted lips; then love with softly lifted cheeks, eyes that smile and a small soft closed-lip smile, a faint warm blush. Every feeling lives in small, flowing physical changes. Gentle, warm, beautiful.

Warm moonlight on both faces, extremely subtle purple tint. Hand-drawn 2D anime, cel-shaded, flat clean skin shading, colours as in <IMAGE_0>.

The final second is framed exactly like the first: Olaris's whole head with the night sky above it, Madeline down to her waist, the spired railing posts along the lower right edge, the whole moon at upper right, the ocean on FRAME LEFT; the tripod holds this frame for all 15 seconds.

Sound: her soft voice over gentle ocean waves.
```

**Second example (new Grok Imagine layout via chat — hair lock refinement):**

```
CRITICAL HAIR RULE FIRST: Madeline has ZERO braid on the side of her head. The side of her head facing the camera is only smooth loose pale blonde hair and purple flowers. There is no braid on the left side of her head, no braid on the right side of her head, no braid on the temple, no braid on the cheek, no extra braid anywhere on the head. The only braid is the single thick one that starts at the nape and hangs down her back, matching the SIDE VIEW of her character sheet exactly. This is non-negotiable.
Use the starting image as the exact locked first frame and composition for the entire 15-second continuous shot. Preserve Madeline’s exact face, outfit and proportions. Preserve Olaris’s exact face, hair, outfit and proportions. Fixed locked camera, zero drift. Ocean left, railing and purple flowers right, moon upper right identical to the starting image. Both characters fully in frame. Olaris always on screen. Hair stays exactly as the character sheet SIDE VIEW for the full shot — no braid on the side of the head.
BLINDFOLD: solid soft heavy cotton cloth that stays completely intact. Never rips or stretches.
0-5s: Madeline starts serene, eyes closed under the blindfold, soft trusting smile. Blindfold starts held in both of Olaris’s hands. He slowly lifts it upward. Once it clears her face, he lets go of the end in his right hand and the intact blindfold falls behind her head. Her eyes open around 4-5 seconds.
5-8s: Wonder. She takes in the scenery with loving awe. Gentle fluid head movement, lips softly parted, not speaking. Olaris watches with a soft warm affectionate smile.
8-15s: She says “Olaris… this place… it’s so beautiful.” with natural soft lip movement. Then her eyes turn first and her head follows in a slow smooth turn toward him. Their eyes meet and they hold the warm loving look to the end, leaning slightly closer. Small soft smiles, one slow blink. Both breathe softly.
Warm moonlight, subtle purple tint. Hand-drawn 2D anime, cel-shaded, matching the starting image. Pure love, wonder and awe. No tears, no sparkles. Absolutely no braid on the side of her head.
```

---

## Development Story

The first five episodes were written and rewritten over approximately five years while the writing craft was being developed to the level required for the series. Grok use began around December 2024. Grok was used as a primary editorial collaborator with explicit parameters for the target quality of the work.

By early 2026 the writing had reached the intended standard: rich, lived-in lore and characters designed to be cared about or actively opposed. Attention then shifted to animation. Advances in Grok Imagine made high-quality cinematic generation viable for a solo production. The cold open has been completed to the current state through continuous generation, critique, and refinement. The remaining work is the blindfold removal scene, which is also serving as the live test case for the new agent pipeline.

Three to four years earlier, while testing story themes for proof of concept, the HikariSixLands YouTube channel reached 90 subscribers. Posting paused once the refinement and animation work began; a relaunch is planned after the cold open and Episode 1 are ready.

---

## Why Ultra Access Matters

Ultra would directly accelerate:
- Completion of the final cold open scene and full Episode 1
- Iteration speed on the agent production pipeline
- Scaling of the Fan Agent and supporting ecosystem tools (which also serve as the live beta for the real-world Hikari app)
- Broader use of Grok Build, Imagine, and related capabilities across the series
- Gameplay simulations and refinement of the fully designed card game until it reaches the intended level of intensity and joy

The cold open is the proof of concept. The pipeline and Fan Agent are the systems being built to make the rest of the series sustainable.

MVP portions of the builds are planned to launch alongside the cold open. The Fan Agent will create GIFs and drop stills, music, prompts used, and techniques to socials and other fans in real time as subsequent scenes are produced and completed.

---

## Current Status

- First 5 episodes: written
- Episode 1 cold open: fully assembled (editing, music, sound design, and voice-over complete; the blindfold removal scene is the final piece requiring a video and voice-over update)
- Agent production pipeline: in active testing on the blindfold removal scene (final piece of the cold open); its final video is one generation driven by all of the approved sequenced stills
- Fan Agent / Agent Land: design complete, implementation in progress

**Next:** Finish the final cold open scene with the new pipeline, then begin expanding the surrounding production and ecosystem tools.
