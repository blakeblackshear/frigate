import type { SectionConfigOverrides } from "./types";

const classification: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/custom_classification/object_classification",
    restartRequired: ["bird.enabled"],
    hiddenFields: ["custom"],
    advancedFields: [],
    uiSchema: {
      bird: {
        "ui:after": { render: "BirdGeomodelSpecies" },
        geomodel: {
          latitude: {
            // the numeric bounds would otherwise render these as a slider,
            // which is impractical for entering decimal degree coordinates
            "ui:widget": "text",
          },
          longitude: {
            "ui:widget": "text",
          },
        },
      },
    },
  },
};

export default classification;
