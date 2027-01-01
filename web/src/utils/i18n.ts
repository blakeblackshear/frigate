import i18n, { t } from "i18next";
import { initReactI18next } from "react-i18next";
import HttpBackend from "i18next-http-backend";
import { EventType } from "@/types/search";
import { baseUrl } from "@/api/baseUrl";

export const getTranslatedLabel = (
  label: string,
  type: EventType = "object",
) => {
  if (!label) return "";

  // manual labels are sub labels; bird classification publishes scientific
  // species names, which resolve through the sub_label translation keys and
  // fall back to the stored name for values without a translation
  if (type === "manual") return getTranslatedSubLabel(label);

  const normalize = (s: string) =>
    s
      .trim()
      .replace(/[-'\s]+/g, "_")
      .replace(/__+/g, "_")
      .replace(/^_+|_+$/g, "")
      .toLowerCase();

  const key = normalize(label);

  const ns = type === "audio" ? "audio" : "objects";

  return t(key, { ns });
};

// bird classification publishes scientific species names as sub labels;
// translations resolve through sub_label keys in the objects namespace and
// unknown or untranslated values fall back to the stored name. Detector
// attribute values like delivery company names translate through their
// plain key, so callers must pass labelKey only for attribute values and
// never for face names or other user entered labels
export const getTranslatedSubLabel = (
  subLabel: string | undefined,
  fallback?: string,
  /** translated through the plain detector label key, for attribute
   * values like delivery logos; face names and manual labels are user
   * values that must be preserved, so callers must opt in explicitly */
  labelKey?: boolean,
) => {
  if (!subLabel) return "";

  const label = subLabel.trim();
  const key = `sub_label.${label.replace(/[-'\s]+/g, "_").toLowerCase()}`;

  if (i18n.exists(key, { ns: "objects" })) {
    return i18n.t(key, { ns: "objects" });
  }

  if (labelKey) {
    const plainKey = label.replace(/[-'\s]+/g, "_").toLowerCase();

    if (i18n.exists(plainKey, { ns: "objects" })) {
      return i18n.t(plainKey, { ns: "objects" });
    }
  }

  return fallback ?? subLabel;
};

i18n
  .use(initReactI18next)
  .use(HttpBackend)
  .init({
    fallbackLng: "en", // use en if detected lng is not available

    backend: {
      loadPath: `${baseUrl}locales/{{lng}}/{{ns}}.json?v=${import.meta.env.VITE_GIT_COMMIT_HASH || "unknown"}`,
    },

    ns: [
      "common",
      "objects",
      "audio",
      "components/auth",
      "components/camera",
      "components/dialog",
      "components/filter",
      "components/icons",
      "components/input",
      "components/player",
      "views/chat",
      "views/classificationModel",
      "views/configEditor",
      "views/events",
      "views/explore",
      "views/exports",
      "views/faceLibrary",
      "views/live",
      "views/motionSearch",
      "views/recording",
      "views/replay",
      "views/search",
      "views/settings",
      "views/system",
      "config/cameras",
      "config/global",
      "config/groups",
      "config/validation",
    ],
    defaultNS: "common",

    react: {
      transSupportBasicHtmlNodes: true,
      transKeepBasicHtmlNodesFor: [
        "br",
        "strong",
        "i",
        "em",
        "li",
        "p",
        "code",
        "span",
        "p",
        "ul",
        "li",
        "ol",
      ],
    },
    interpolation: {
      escapeValue: false, // react already safes from xss
    },
    keySeparator: ".",
    parseMissingKeyHandler: (key: string) => {
      const parts = key.split(".");

      if (parts[0] === "time" && parts[1]?.includes("formattedTimestamp")) {
        // Extract the format type from the last part (12hour, 24hour)
        const formatType = parts[parts.length - 1];

        // Return actual date-fns format strings as fallbacks
        const formatDefaults: Record<string, string> = {
          "12hour": "h:mm aaa",
          "24hour": "HH:mm",
        };

        if (formatDefaults[formatType]) {
          return formatDefaults[formatType];
        }
      }

      // Handle special cases for objects and audio
      if (parts[0] === "object" || parts[0] === "audio") {
        return (
          parts[1]
            ?.split("_")
            .map(
              (word) =>
                word.charAt(0).toUpperCase() + word.slice(1).toLowerCase(),
            )
            .join(" ") || key
        );
      }

      // For nested keys, try to make them more readable
      if (parts.length > 1) {
        const lastPart = parts[parts.length - 1];
        return lastPart
          .split("_")
          .map(
            (word) =>
              word.charAt(0).toUpperCase() + word.slice(1).toLowerCase(),
          )
          .join(" ");
      }

      // For single keys, just smart-capitalize and format
      return key
        .split("_")
        .map(
          (word) => word.charAt(0).toUpperCase() + word.slice(1).toLowerCase(),
        )
        .join(" ");
    },
  });

export default i18n;
