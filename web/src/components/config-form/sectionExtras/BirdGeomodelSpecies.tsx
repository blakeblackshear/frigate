import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { useTranslation } from "react-i18next";
import { LuChevronDown, LuChevronRight, LuRefreshCw } from "react-icons/lu";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { FrigateConfig } from "@/types/frigateConfig";
import { getTranslatedSubLabel } from "@/utils/i18n";

type GeomodelSpeciesResponse = {
  species: { name: string; common_name: string; score: number }[];
  week: number;
  threshold: number;
};

export default function BirdGeomodelSpecies() {
  const { t } = useTranslation(["views/settings"]);
  const [open, setOpen] = useState(false);

  // only fetch while the list is expanded
  const { data, error, isLoading, mutate } = useSWR<GeomodelSpeciesResponse>(
    open ? "classification/bird/geomodel" : null,
    {
      revalidateOnFocus: false,
      refreshInterval: 0,
    },
  );

  // the endpoint serves the saved configuration, so refetch whenever the
  // saved geomodel settings change
  const { data: config } = useSWR<FrigateConfig>("config", {
    revalidateOnFocus: false,
  });
  const savedGeomodel = config?.classification?.bird?.geomodel;
  const savedGeomodelKey = savedGeomodel
    ? `${savedGeomodel.enabled}-${savedGeomodel.latitude}-${savedGeomodel.longitude}-${savedGeomodel.threshold}`
    : "disabled";

  const lastGeomodelKey = useRef<string | null>(null);

  useEffect(() => {
    if (!open || lastGeomodelKey.current === savedGeomodelKey) return;

    lastGeomodelKey.current = savedGeomodelKey;
    mutate();
  }, [savedGeomodelKey, open, mutate]);

  return (
    <Collapsible open={open} onOpenChange={setOpen} className="mt-2">
      <div className="flex items-center justify-between gap-2">
        <CollapsibleTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-auto gap-1.5 px-0 text-sm font-medium text-primary hover:bg-transparent hover:text-primary"
          >
            {open ? (
              <LuChevronDown className="size-4" />
            ) : (
              <LuChevronRight className="size-4" />
            )}
            {data?.species
              ? t("enrichments.birdClassification.geomodelSpecies.count", {
                  count: data.species.length,
                })
              : t("enrichments.birdClassification.geomodelSpecies.title")}
          </Button>
        </CollapsibleTrigger>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="size-7 text-muted-foreground"
          aria-label={t(
            "enrichments.birdClassification.geomodelSpecies.refresh",
          )}
          onClick={() => mutate()}
        >
          <LuRefreshCw className="size-4" />
        </Button>
      </div>
      <div className="mt-1 text-xs text-muted-foreground">
        {t("enrichments.birdClassification.geomodelSpecies.desc")}
      </div>
      <CollapsibleContent className="mt-2 flex flex-col gap-2">
        {error || !data ? (
          isLoading ? (
            <ActivityIndicator />
          ) : (
            <div className="text-sm text-muted-foreground">
              {t("enrichments.birdClassification.geomodelSpecies.unavailable")}
            </div>
          )
        ) : (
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
                      {getTranslatedSubLabel(entry.name, entry.common_name)}
                    </td>
                    <td className="py-0.5 text-right tabular-nums">
                      {Math.round(entry.score * 100)}%
                    </td>
                  </tr>
                ))}
                {data.species.length === 0 && (
                  <tr>
                    <td
                      colSpan={2}
                      className="py-0.5 text-sm text-muted-foreground"
                    >
                      {t(
                        "enrichments.birdClassification.geomodelSpecies.emptyList",
                      )}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </CollapsibleContent>
    </Collapsible>
  );
}
