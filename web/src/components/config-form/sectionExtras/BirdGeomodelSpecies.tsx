import useSWR from "swr";
import { useTranslation } from "react-i18next";
import { LuRefreshCw } from "react-icons/lu";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Button } from "@/components/ui/button";
import Heading from "@/components/ui/heading";
import { cn } from "@/lib/utils";

type GeomodelSpeciesResponse = {
  species: { name: string; common_name: string; score: number }[];
  week: number;
  threshold: number;
};

export default function BirdGeomodelSpecies() {
  const { t } = useTranslation(["views/settings"]);

  const { data, error, isLoading, mutate } = useSWR<GeomodelSpeciesResponse>(
    "classification/bird/geomodel",
    {
      revalidateOnFocus: false,
      refreshInterval: 0,
    },
  );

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
      <div
        className={cn(
          "flex flex-wrap gap-1.5 rounded-lg border border-secondary-foreground/10 bg-secondary/30 p-2.5",
          data.species.length === 0 && "text-muted-foreground",
        )}
      >
        {data.species.length ? (
          data.species.map((entry) => (
            <span
              key={entry.name}
              title={`${entry.name} (${Math.round(entry.score * 100)}%)`}
              className="rounded-full bg-secondary-foreground/10 px-2 py-0.5 text-xs"
            >
              {entry.common_name}
            </span>
          ))
        ) : (
          <span className="text-xs">
            {t("enrichments.birdClassification.geomodelSpecies.unavailable")}
          </span>
        )}
      </div>
    </div>
  );
}
