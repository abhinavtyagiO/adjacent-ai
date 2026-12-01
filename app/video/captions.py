"""Shared caption timing and presets for newly compiled advertisements."""

import math


def minimum_frames(text: str) -> int:
    """Keep the existing reading-time floor at 30 frames per second."""
    return math.ceil(30 * max(1.4, len(text) / 21, len(text.split()) / 3.2))


def social_white_layout(captions):
    """Use the approved timeline and place each caption in the upper social safe area."""
    from app.video.schemas import CaptionLayer, CaptionLayout, CaptionPosition

    return CaptionLayout(
        layers=[
            CaptionLayer(
                id=f"caption-{index:03d}",
                start_frame=caption["start_frame"],
                end_frame=caption["end_frame"],
                position=CaptionPosition(x=0.5, y=0.27),
            )
            for index, caption in enumerate(captions, 1)
        ]
    )


def caption_ranges(plan):
    """Compare the effective ranges of old specs and layered revisions."""
    rows = plan.caption_layout.layers if plan.caption_layout else plan.captions
    return [(row.start_frame, row.end_frame) for row in rows]
