import type { SectionConfigOverrides } from "./types";

const classification: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/custom_classification/object_classification",
    restartRequired: ["bird.enabled"],
    hiddenFields: ["custom"],
    advancedFields: [],
    uiSchema: {
      bird: {
        geomodel: {
          latitude: {
            // the numeric bounds would otherwise render these as a slider,
            // which is impractical for entering decimal degree coordinates
            "ui:widget": "text",
          },
          longitude: {
            "ui:widget": "text",
          },
          threshold: {
            // the species list belongs to the geographic filter and shows
            // below its last control
            "ui:after": { render: "BirdGeomodelSpecies" },
          },
        },
      },
    },
  },
};

export default classification;
