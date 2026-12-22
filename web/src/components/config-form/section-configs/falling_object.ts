import type { SectionConfigOverrides } from "./types";

const falling_object: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/falling_object_detection",
    messages: [
      {
        key: "wrong-camera-type",
        messageKey: "configMessages.fallingObject.wrongCameraType",
        severity: "info",
        condition: (ctx) =>
          ctx.level === "camera" &&
          !!ctx.fullCameraConfig &&
          ctx.fullCameraConfig.type !== "falling_object",
      },
      {
        key: "record-disabled",
        health: true,
        messageKey: "configMessages.fallingObject.recordDisabled",
        severity: "warning",
        condition: (ctx) =>
          ctx.fullCameraConfig?.type === "falling_object" &&
          ctx.fullCameraConfig.record.enabled === false,
      },
      {
        key: "no-areas",
        health: true,
        messageKey: "configMessages.fallingObject.noAreas",
        severity: "warning",
        condition: (ctx) => {
          if (ctx.fullCameraConfig?.type !== "falling_object") return false;
          const areas =
            (ctx.formData?.areas as unknown) ??
            ctx.fullCameraConfig.falling_object?.areas;
          return !areas || Object.keys(areas).length === 0;
        },
      },
    ],
    fieldOrder: ["enabled", "areas", "motion"],
    fieldGroups: {
      targets: ["areas"],
      analysis: ["motion"],
    },
    hiddenFields: [],
    advancedFields: [
      "motion.max_area",
      "motion.analysis_height",
      "motion.background_alpha",
      "motion.scene_change_threshold",
      "motion.min_track_points",
      "motion.min_track_seconds",
      "motion.min_displacement",
      "motion.min_straightness",
      "motion.min_speedup",
      "motion.min_downward_progress",
      "motion.max_gap_seconds",
      "motion.max_track_seconds",
    ],
    hideReset: true,
    restartRequired: [],
    uiSchema: {
      // Building areas are drawn on the camera image rather than typed as
      // normalized coordinates. This field manages both area polygons and
      // their optional floor polygons.
      areas: {
        "ui:field": "FallingObjectAreasField",
      },
    },
  },
};

export default falling_object;
