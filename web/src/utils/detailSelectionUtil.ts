import { REVIEW_PADDING, type ReviewSegment } from "@/types/review";

/**
 * Decide whether the detail stream selection is still in context.
 *
 * The selection is intentionally kept after its event ends so the full
 * trajectory does not vanish the moment playback reaches end_time. It is,
 * however, scoped to the review that contains the selected event IDs:
 * once playback enters a later review or moves past the padded review window
 * the old selection would be stale and is cleared.
 *
 * Selecting an event may seek to its detect-stream start, which can be earlier
 * than the review start when the object was tracked before the review began
 * (for example while aligning the annotation offset), so earlier times are
 * not treated as stale on their own.
 */
export function shouldKeepDetailSelection(
  selectedObjectIds: string[],
  reviewItems: ReviewSegment[] | undefined,
  effectiveTime: number,
): boolean {
  if (!reviewItems || selectedObjectIds.length === 0) return true;

  const selectedSet = new Set(selectedObjectIds);
  const selectedReviews = reviewItems.filter((review) =>
    review.data?.detections?.some((id) => selectedSet.has(id)),
  );

  if (selectedReviews.length === 0) return false;

  const overlappingNewReview = reviewItems.some((review) => {
    if (selectedReviews.includes(review)) return false;
    const start = review.start_time ?? 0;
    if (effectiveTime < start) return false;
    // A missing end_time means the review is still active. It covers the
    // current playback time until the backend closes it and sends an end.
    if (review.end_time != null && effectiveTime > review.end_time)
      return false;
    // Ignore reviews that started earlier than the selected one (for example
    // an overlapping significant motion item). A review that starts later is
    // a new context and must not show the old trajectory.
    return selectedReviews.every(
      (selected) => start >= (selected.start_time ?? 0),
    );
  });

  if (overlappingNewReview) return false;

  return selectedReviews.some((review) => {
    if (review.end_time == null) return true;
    return effectiveTime <= review.end_time + REVIEW_PADDING;
  });
}
