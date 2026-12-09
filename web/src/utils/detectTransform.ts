/**
 * Transform normalized [0, 1] coordinates from a rotated detect stream
 * (using ffmpeg rotate=deg*PI/180:ow=rotw(...):oh=roth(...)) back to the
 * unrotated record stream's normalized [0, 1] coordinate space.
 */
export function transformDetectPoint(
  u: number,
  v: number,
  rotationDeg: number,
  videoWidth: number,
  videoHeight: number,
  clamp = true,
): [number, number] {
  if (rotationDeg === 0 || videoWidth <= 0 || videoHeight <= 0) {
    return [u, v];
  }

  // Inverse of rotate=rotationDeg*PI/180 is rotating by -rotationDeg
  const invRad = (-rotationDeg * Math.PI) / 180;
  const cosInv = Math.cos(invRad);
  const sinInv = Math.sin(invRad);
  const absCos = Math.abs(cosInv);
  const absSin = Math.abs(sinInv);

  const wRot = videoWidth * absCos + videoHeight * absSin;
  const hRot = videoWidth * absSin + videoHeight * absCos;

  const dx = (u - 0.5) * wRot;
  const dy = (v - 0.5) * hRot;

  const xRec = dx * cosInv - dy * sinInv;
  const yRec = dx * sinInv + dy * cosInv;

  let uRec = xRec / videoWidth + 0.5;
  let vRec = yRec / videoHeight + 0.5;

  if (clamp) {
    uRec = Math.min(1, Math.max(0, uRec));
    vRec = Math.min(1, Math.max(0, vRec));
  }

  return [uRec, vRec];
}

/**
 * Transform a normalized [x, y, width, height] bounding box from a rotated
 * detect stream back to the unrotated record stream's coordinate space.
 */
export function transformDetectBox(
  box: number[],
  rotationDeg: number,
  videoWidth: number,
  videoHeight: number,
): number[] {
  if (rotationDeg === 0 || videoWidth <= 0 || videoHeight <= 0) {
    return box;
  }

  const [x, y, w, h] = box;
  const corners: [number, number][] = [
    [x, y],
    [x + w, y],
    [x, y + h],
    [x + w, y + h],
  ];
  const transformed = corners.map(([cx, cy]) =>
    transformDetectPoint(cx, cy, rotationDeg, videoWidth, videoHeight, true),
  );
  const xs = transformed.map(([tx]) => tx);
  const ys = transformed.map(([, ty]) => ty);
  const minX = Math.min(...xs);
  const minY = Math.min(...ys);
  const maxX = Math.max(...xs);
  const maxY = Math.max(...ys);
  return [minX, minY, maxX - minX, maxY - minY];
}
