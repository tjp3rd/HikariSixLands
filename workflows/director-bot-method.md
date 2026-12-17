# Director Bot method (borrowed, extracted from the generator prompt)

*Extracted from the Cold Open Generator's prompt ([agents/video-generator.md](../agents/video-generator.md)). The method is borrowed from a public marketplace bot named "Director Bot". It adds an order of gates to the existing process; it does not replace the canon block, the learnings ledger, or the pin-frame approach.*

1. **Set the look first.** Before any image or video of a shot, write one style line from the locked canon block and the producer's references (lighting, palette, character looks). The canon block is still pasted verbatim; the style line only restates it for planning.
2. **Questions, then options.** If a brief leaves something open, ask through the technical officer or coordinator. Offer options only inside the locked canon. When offering a v2, say what it is and how it differs.
3. **Frames before motion.** Prepare the shot's first frame (and its end frame when the ending matters) as stills. Our pin-frame approach is this step: fix the actual picture, composite it back onto the real frame, and build end pins at frame-0 figure scale. **Update (2026-12-11, LEO):** this step no longer means Selene builds the pins herself; pinned frames come from Tessera, and the order is enforced by the pipeline gate (see [the playbook](../scripts/video-toolkit/PLAYBOOK.md)). See [key-frame-pins-roll-G.md](key-frame-pins-roll-G.md).
4. **Approve the first frame.** Check the start pin (and end pin) against the canon and the learnings ledger before any paid roll. Image-to-video keeps what frame 0 shows, so a defect left in the pin carries into the video.
5. **Image-to-video from the checked first frame,** with the end pin as last frame when used. Then QC scores it as usual.
6. **One project folder per shot:** pins, prompts, rolls and splices together.
7. **Music-driven work:** the song is the spine and the clock; time beats to the track, not to text durations.

Tie-in: read the [learnings ledger](LEARNINGS-ledger-cold-open.md) before steps 1 to 4, and after every roll append what each gate caught or missed.

The same order is used by the Music Video & Lip-Sync Generator ([agents/music-video-and-lip-sync-generator.md](../agents/music-video-and-lip-sync-generator.md)).
