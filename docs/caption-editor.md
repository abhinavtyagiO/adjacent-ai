# Editing video captions

New automatic videos use Social White. It places bold TikTok Sans in a rounded white box fitted to the caption. Social Outline uses a white caption with a dark stroke. Social Dark uses white text on a dark box.

## Edit a finished video

1. Open a finished video and choose **Edit captions**.
2. Click or tap a caption and drag it on the preview. You can also choose a caption from the list and use the arrow keys. Hold Shift for larger steps.
3. Change the selected caption’s preset, font, weight, size, colors or alignment. Play or scrub to check the rest of the video. Safe-area guides show where social apps may cover the picture.
4. If you need two captions to appear together, open **Custom caption timing**. Adjust their frame ranges, move the boxes apart and confirm the timing change. The opening order and minimum reading time still apply.
5. Choose **Apply changes and render** to save a new video revision. You can leave while it renders and return through the Videos page. Use **Render history** to open and download older versions.

Each caption has its own controls. Captions remain centered on their saved positions as their boxes grow or shrink. The composition keeps the full text box inside the frame and reserves room for any approved brand label or call to action. The guides and selection outline only appear in the editor.

Use **Edit and reapprove wording** to change the actual text. The caption editor keeps the approved words, brand label and call to action. Applying edits reuses the saved media. **Find another background** is a separate action and uses the existing media selection workflow.

## How it works

- `VideoPlan.captions` contains the approved text and original frame ranges. The optional `caption_layout` contains one layer per caption in the same order. Layer IDs are stable and each position is the center of its box as a fraction of the 1080 × 1920 composition.
- Layout version 1 supports `APPROVED` timing and explicit `CUSTOM` timing. Frame ranges include the start frame and exclude the end frame. A layout can change when approved text appears. Copy changes still require a new concept approval.
- The editor holds changes in memory. `CompositionPreview` plays the frozen source files through the private preview proxy. The Player and server renderer both use `CaptionTrack` and `placeCaption` for line wrapping, measurement and placement. They load the same bundled fonts before measuring the layered captions.
- `POST /v1/video-specs/{spec_id}/caption-render` checks the expected revision, concept approval and exact saved media. It saves the updated spec and queues a render in one PostgreSQL transaction. Another edit to the same spec must wait for the active render. A render job keeps its own immutable inputs.
- The preview checks for overlapping boxes. The render worker repeats the measurement after loading the local fonts so direct API requests also go through that check. Render diagnostics include the renderer version, caption layout version, font weights and render time.
- Existing specs without a layer layout still use their original Arial subtitle layout. Opening the editor creates a temporary starting layout based on that style. The new editable Arial option uses bundled Liberation Sans. Applying the first layered edit creates a new revision with the same approved words and media. Earlier renders keep their original inputs and files.

Here is the body for a caption-only edit to a video with one approved caption covering frames 0 through 299. The values in `style` can override the selected preset.

```json
{
  "expected_revision": 1,
  "layout": {
    "version": 1,
    "timing": "APPROVED",
    "layers": [
      {
        "id": "caption-001",
        "start_frame": 0,
        "end_frame": 300,
        "position": {"x": 0.41, "y": 0.34},
        "style": {"preset": "SOCIAL_WHITE"}
      }
    ]
  }
}
```

## Checks

Run the PostgreSQL suite with `RUN_REAL_RENDER=1` and set `RENDER_BROWSER_EXECUTABLE` to your local Chromium or Chrome executable. The render tests use generated portrait footage and images. They inspect decoded 1080 × 1920 frames from both templates, including a Product Reveal with two simultaneous approved captions.

Run `npm test` and `npm run test:e2e` in `frontend`. See the [frontend guide](phase2c.md) for the test database and browser setup. The Playwright test moves a caption with a mouse, touch and the keyboard, then compares the preview box with its position in the exported MP4. It also reopens the editor to verify the saved revision.
