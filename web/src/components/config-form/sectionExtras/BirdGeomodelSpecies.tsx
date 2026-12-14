import useSWR from "swr";
import i18next from "i18next";
import { useTranslation } from "react-i18next";
import { LuRefreshCw } from "react-icons/lu";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Button } from "@/components/ui/button";
import Heading from "@/components/ui/heading";

type GeomodelSpeciesResponse = {
  species: { name: string; common_name: string; score: number }[];
  week: number;
  threshold: number;
};

type GeomodelSpeciesEntry = GeomodelSpeciesResponse["species"][number];

export default function BirdGeomodelSpecies() {
  const { t } = useTranslation(["views/settings"]);

  const { data, error, isLoading, mutate } = useSWR<GeomodelSpeciesResponse>(
    "classification/bird/geomodel",
    {
      revalidateOnFocus: false,
      refreshInterval: 0,
    },
  );

  // bird species keys live in the objects namespace; a translation is only
  // used when it actually resolves for the active language chain, so the
  // display falls back to the English common name instead of the key
  const speciesName = (entry: GeomodelSpeciesEntry) => {
    const key = `sub_label.${entry.name
      .trim()
      .replace(/[-'\s]+/g, "_")
      .toLowerCase()}`;

    return i18next.exists(key, { ns: "objects" })
      ? i18next.t(key, { ns: "objects" })
      : entry.common_name;
  };

  // the endpoint returns an error while the filter is disabled, the location
  // is not configured, or the geomodel files are still downloading
  if (isLoading || error || !data) {
    return (
      <div className="mt-2">
        {isLoading ? (
          <ActivityIndicator />
        ) : (
          <div className="text-sm text-muted-foreground">
            {t("enrichments.birdClassification.geomodelSpecies.unavailable")}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="mt-2 flex flex-col gap-1.5">
      <div className="flex items-center gap-2">
        <Heading as="h4">
          {t("enrichments.birdClassification.geomodelSpecies.count", {
            count: data.species.length,
          })}
        </Heading>
        <Button
          size="icon"
          variant="ghost"
          className="size-4 self-start hover:bg-secondary-foreground/40"
          onClick={() => mutate()}
        >
          <LuRefreshCw className="size-4" aria-label="refresh" />
        </Button>
      </div>
      <div className="text-sm text-muted-foreground">
        {t("enrichments.birdClassification.geomodelSpecies.desc")}
      </div>
      <div className="rounded-lg border border-secondary-foreground/10 bg-secondary/30 p-2.5">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-xs text-muted-foreground">
              <th className="pb-1 text-left font-medium">
                {t("enrichments.birdClassification.geomodelSpecies.name")}
              </th>
              <th className="pb-1 text-right font-medium">
                {t("enrichments.birdClassification.geomodelSpecies.score", {
                  threshold: data.threshold,
                })}
              </th>
            </tr>
          </thead>
          <tbody>
            {data.species.map((entry) => (
              <tr
                key={entry.name}
                title={`${entry.name} (${Math.round(entry.score * 100)}%)`}
              >
                <td className="py-0.5 pr-2">
                  {speciesName(entry)}{" "}
                  <span className="text-xs italic text-muted-foreground">
                    {entry.name}
                  </span>
                </td>
                <td className="py-0.5 text-right tabular-nums">
                  {Math.round(entry.score * 100)}%
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data.species.length === 0 && (
          <div className="text-muted-foreground">
            {t("enrichments.birdClassification.geomodelSpecies.unavailable")}
          </div>
        )}
      </div>
    </div>
  );
}
