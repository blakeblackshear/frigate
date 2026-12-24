import { useContext } from "react";
import { AuthContext } from "@/context/auth-context";

/**
 * Returns true if the current user has access to all cameras.
 * This is used to determine birdseye access: users who can see
 * all cameras should also be able to see the birdseye view.
 *
 * The config only includes the cameras a user can access, so this
 * comes from the server's profile response instead.
 */
export function useHasFullCameraAccess() {
  const { auth } = useContext(AuthContext);
  return auth.fullCameraAccess;
}
