import { useContext } from "react";
import { AuthContext } from "@/context/auth-context";

/**
 * Returns true if the current user's role has no camera list, which
 * is only admin and viewer. The server refuses birdseye to every other
 * role, even one that lists every camera.
 */
export function useHasFullCameraAccess() {
  const { auth } = useContext(AuthContext);
  return auth.fullCameraAccess;
}
