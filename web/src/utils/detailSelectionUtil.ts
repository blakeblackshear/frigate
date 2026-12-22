import { REVIEW_PADDING, type ReviewSegment } from "@/types/review";

/**
 * Return whether the selected detail-stream events still belong to the current
 * review context. Selection survives the event's end so its trajectory is not
 * cleared immediately, but is removed after the padded review window or when a
 * later review begins.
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
    // Ignore earlier overlapping reviews; a later-starting review is a new context.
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
