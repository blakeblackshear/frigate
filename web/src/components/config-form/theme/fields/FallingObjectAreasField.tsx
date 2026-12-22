import type { FieldPathList, FieldProps } from "@rjsf/utils";
import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { LuMap, LuPlus, LuTrash2 } from "react-icons/lu";
import { useForm } from "react-hook-form";
import { Form } from "@/components/ui/form";
import NameAndIdFields from "@/components/input/NameAndIdFields";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import PolygonCanvas from "@/components/settings/PolygonCanvas";
import type { ConfigFormContext } from "@/types/configForm";
import type { FallingObjectAreaConfig } from "@/types/frigateConfig";
import type { Polygon } from "@/types/canvas";
import {
  flattenPoints,
  interpolatePoints,
  parseCoordinates,
} from "@/utils/canvasUtil";

type FallingAreasData = Record<string, FallingObjectAreaConfig>;
const AREA_COLOR = [0, 165, 255];
const FLOOR_COLOR = [255, 128, 0];

function coordinateString(value: string | string[] | undefined): string {
  return Array.isArray(value) ? value.join(",") : (value ?? "");
}

function normalizedPoints(value: string | string[] | undefined): number[][] {
  const points = parseCoordinates(coordinateString(value));
  return points.filter((point) => point.every(Number.isFinite));
}

/**
 * Polygon editor for falling-object building areas.
 *
 * It deliberately reuses the same PolygonCanvas as the masks and zones page,
 * instead of making the user type normalized coordinates by hand.
 */
export function FallingObjectAreasField(props: FieldProps) {
  const { formData, onChange, disabled, readonly, registry } = props;
  const formContext = registry?.formContext as ConfigFormContext | undefined;
  const { t: fallbackT } = useTranslation([
    "config/cameras",
    "views/settings",
    "common",
  ]);
  const t = formContext?.t ?? fallbackT;

  const data: FallingAreasData = useMemo(() => {
    if (!formData || typeof formData !== "object" || Array.isArray(formData)) {
      return {};
    }
    return formData as FallingAreasData;
  }, [formData]);

  const fieldPathId = (props as { fieldPathId?: { path?: FieldPathList } })
    .fieldPathId;
  const fieldPath = useMemo<FieldPathList>(
    () => fieldPathId?.path ?? [],
    [fieldPathId?.path],
  );

  const [dialogOpen, setDialogOpen] = useState(false);
  const [originalKey, setOriginalKey] = useState<string | null>(null);
  const identityForm = useForm<{ name: string; friendly_name: string }>({
    defaultValues: { name: "", friendly_name: "" },
  });
  const draftKey = identityForm.watch("name");
  const friendlyName = identityForm.watch("friendly_name");
  const [floorNumbers, setFloorNumbers] = useState<string[]>([]);
  const [polygons, setPolygons] = useState<Polygon[]>([]);
  const [activePolygonIndex, setActivePolygonIndex] = useState<
    number | undefined
  >(undefined);
  const [editorWidth, setEditorWidth] = useState(900);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const camera =
    formContext?.cameraName ?? formContext?.fullCameraConfig?.name ?? "";
  const detectWidth = formContext?.fullCameraConfig?.detect.width ?? 16;
  const detectHeight = formContext?.fullCameraConfig?.detect.height ?? 9;
  const editorHeight = Math.round((editorWidth * detectHeight) / detectWidth);

  const makePolygon = useCallback(
    (points: number[][], color: number[], name: string): Polygon => ({
      type: "zone",
      typeIndex: 0,
      camera,
      name,
      friendly_name: name,
      enabled: true,
      enabled_in_config: true,
      objects: [],
      points,
      pointsOrder: points.map((_, index) => index),
      distances: [],
      isFinished: points.length >= 3,
      color,
    }),
    [camera],
  );

  const openEditor = useCallback(
    (key: string, area?: FallingObjectAreaConfig) => {
      const nextWidth = Math.min(900, Math.max(280, window.innerWidth - 80));
      setEditorWidth(nextWidth);
      setOriginalKey(area ? key : null);
      identityForm.reset({
        name: key,
        friendly_name: area?.friendly_name ?? "",
      });
      setFloorNumbers(
        (area?.floors ?? []).map((floor) => String(floor.number)),
      );

      const areaPoints = normalizedPoints(area?.coordinates);
      const nextPolygons = [
        makePolygon(
          areaPoints.map(([x, y]) => [
            x * nextWidth,
            (y * nextWidth * detectHeight) / detectWidth,
          ]),
          AREA_COLOR,
          `${key}:building`,
        ),
      ];
      for (const [index, floor] of (area?.floors ?? []).entries()) {
        nextPolygons.push(
          makePolygon(
            normalizedPoints(floor.coordinates).map(([x, y]) => [
              x * nextWidth,
              (y * nextWidth * detectHeight) / detectWidth,
            ]),
            FLOOR_COLOR,
            `${key}:floor:${index}`,
          ),
        );
      }
      setPolygons(nextPolygons);
      setActivePolygonIndex(0);
      setDialogOpen(true);
    },
    [detectHeight, detectWidth, identityForm, makePolygon],
  );

  const newAreaKey = useMemo(() => {
    let index = 1;
    while (Object.prototype.hasOwnProperty.call(data, `area_${index}`)) {
      index += 1;
    }
    return `area_${index}`;
  }, [data]);

  const closeEditor = useCallback(() => {
    setDialogOpen(false);
    setActivePolygonIndex(undefined);
  }, []);

  const changeFloorNumber = useCallback((floorIndex: number, value: string) => {
    setFloorNumbers((previous) =>
      previous.map((item, index) => (index === floorIndex ? value : item)),
    );
  }, []);

  const addFloor = useCallback(() => {
    setFloorNumbers((previous) => [...previous, ""]);
    setPolygons((previous) => [
      ...previous,
      makePolygon([], FLOOR_COLOR, `${draftKey}:floor:${previous.length - 1}`),
    ]);
    setActivePolygonIndex(polygons.length);
  }, [draftKey, makePolygon, polygons.length]);

  const removeFloor = useCallback((floorIndex: number) => {
    const polygonIndex = floorIndex + 1;
    setFloorNumbers((previous) =>
      previous.filter((_, index) => index !== floorIndex),
    );
    setPolygons((previous) =>
      previous.filter((_, index) => index !== polygonIndex),
    );
    setActivePolygonIndex((previous) => {
      if (previous === undefined) return previous;
      if (previous === polygonIndex) return 0;
      return previous > polygonIndex ? previous - 1 : previous;
    });
  }, []);

  const areaPolygon = polygons[0];
  const areaIncomplete =
    !areaPolygon || !areaPolygon.isFinished || areaPolygon.points.length < 3;
  const floorIncomplete = polygons
    .slice(1)
    .some((polygon) => !polygon.isFinished || polygon.points.length < 3);
  const trimmedKey = draftKey.trim();
  const keyMissing = trimmedKey.length < 1;
  const keyTaken =
    trimmedKey !== originalKey &&
    Object.prototype.hasOwnProperty.call(data, trimmedKey);
  const floorNumbersMissing = floorNumbers.some(
    (value) => value.trim() === "" || !Number.isInteger(Number(value)),
  );
  const floorNumbersDuplicate =
    !floorNumbersMissing &&
    new Set(floorNumbers.map((value) => Number(value))).size !==
      floorNumbers.length;
  const canSave =
    !areaIncomplete &&
    !floorIncomplete &&
    !keyMissing &&
    !keyTaken &&
    !floorNumbersMissing &&
    !floorNumbersDuplicate;

  const normalizedDraftPolygon = useCallback(
    (polygon: Polygon) =>
      flattenPoints(
        interpolatePoints(polygon.points, editorWidth, editorHeight, 1, 1),
      ).join(","),
    [editorWidth, editorHeight],
  );

  const handleSave = useCallback(() => {
    if (!canSave || !areaPolygon) return;

    const next: FallingAreasData = { ...data };
    if (originalKey && originalKey !== trimmedKey) {
      delete next[originalKey];
    }
    next[trimmedKey] = {
      friendly_name: friendlyName.trim() || null,
      coordinates: normalizedDraftPolygon(areaPolygon),
      floors: floorNumbers.map((number, index) => ({
        number: Number(number),
        coordinates: normalizedDraftPolygon(polygons[index + 1]),
      })),
    };
    onChange(next, fieldPath);
    setDialogOpen(false);
  }, [
    areaPolygon,
    canSave,
    data,
    fieldPath,
    floorNumbers,
    friendlyName,
    normalizedDraftPolygon,
    onChange,
    originalKey,
    polygons,
    trimmedKey,
  ]);

  const removeArea = useCallback(
    (key: string) => {
      const next: FallingAreasData = { ...data };
      delete next[key];
      onChange(next, fieldPath);
    },
    [data, fieldPath, onChange],
  );

  const prefix = "configForm.fallingObjectAreas";
  const label = t(`${prefix}.title`, { ns: "views/settings" });
  const description = t(`${prefix}.description`, { ns: "views/settings" });
  const entries = Object.entries(data);

  return (
    <div className="space-y-3">
      <div>
        <p className="text-sm font-medium">{label}</p>
        <p className="text-sm text-muted-foreground">{description}</p>
      </div>

      {entries.length === 0 ? (
        <div className="rounded-md border border-dashed p-4 text-sm text-muted-foreground">
          {t(`${prefix}.empty`, { ns: "views/settings" })}
        </div>
      ) : (
        <div className="space-y-2">
          {entries.map(([key, area]) => {
            const points = normalizedPoints(area.coordinates).length;
            const floorCount = area.floors?.length ?? 0;
            return (
              <div
                key={key}
                className="flex items-center justify-between gap-3 rounded-md border p-3"
              >
                <div className="min-w-0">
                  <div className="truncate text-sm font-medium">
                    {area.friendly_name || key}
                  </div>
                  <div className="truncate text-xs text-muted-foreground">
                    {key} · {points}{" "}
                    {t(`${prefix}.points`, { ns: "views/settings" })} ·{" "}
                    {floorCount}{" "}
                    {t(`${prefix}.floorsUnit`, { ns: "views/settings" })}
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={disabled || readonly}
                    onClick={() => openEditor(key, area)}
                  >
                    <LuMap className="mr-1.5 size-4" />
                    {t("button.edit", { ns: "common" })}
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    disabled={disabled || readonly}
                    aria-label={t("button.delete", { ns: "common" })}
                    onClick={() => removeArea(key)}
                  >
                    <LuTrash2 className="size-4" />
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={disabled || readonly}
        onClick={() => openEditor(newAreaKey)}
      >
        <LuPlus className="mr-1.5 size-4" />
        {t(`${prefix}.addArea`, { ns: "views/settings" })}
      </Button>

      <Dialog open={dialogOpen} onOpenChange={(open) => !open && closeEditor()}>
        <DialogContent className="max-h-[95dvh] max-w-5xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {originalKey
                ? t(`${prefix}.editTitle`, { ns: "views/settings" })
                : t(`${prefix}.newTitle`, { ns: "views/settings" })}
            </DialogTitle>
            <DialogDescription>
              {t(`${prefix}.drawHint`, { ns: "views/settings" })}
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4">
            <Form {...identityForm}>
              <NameAndIdFields
                type="falling_object"
                control={identityForm.control}
                nameField="friendly_name"
                idField="name"
                nameLabel={t(`${prefix}.buildingName`, {
                  ns: "views/settings",
                })}
                placeholderName={t(`${prefix}.buildingNamePlaceholder`, {
                  ns: "views/settings",
                })}
                idDescription={t(`${prefix}.keyHint`, { ns: "views/settings" })}
                idVisible={!!originalKey}
                idDisabled={!!originalKey}
                autoFillId={!originalKey}
              />
            </Form>

            {keyMissing && (
              <p className="text-xs text-destructive">
                {t(`${prefix}.keyRequired`, { ns: "views/settings" })}
              </p>
            )}
            {keyTaken && (
              <p className="text-xs text-destructive">
                {t(`${prefix}.keyTaken`, { ns: "views/settings" })}
              </p>
            )}

            <div
              className="relative mx-auto overflow-hidden rounded-md border bg-black"
              style={{ width: editorWidth, height: editorHeight }}
              ref={containerRef}
            >
              {areaPolygon && (
                <PolygonCanvas
                  containerRef={containerRef}
                  camera={camera}
                  width={editorWidth}
                  height={editorHeight}
                  polygons={polygons}
                  setPolygons={setPolygons}
                  activePolygonIndex={activePolygonIndex}
                  hoveredPolygonIndex={null}
                  selectedZoneMask={undefined}
                  snapPoints={false}
                />
              )}
            </div>

            <div className="space-y-2 border-t pt-3">
              <div>
                <p className="text-sm font-medium">
                  {t(`${prefix}.floors`, { ns: "views/settings" })}
                </p>
                <p className="text-xs text-muted-foreground">
                  {t(`${prefix}.floorHelp`, { ns: "views/settings" })}
                </p>
              </div>

              <Button
                type="button"
                variant={activePolygonIndex === 0 ? "default" : "outline"}
                size="sm"
                className="w-full justify-start"
                onClick={() => setActivePolygonIndex(0)}
              >
                {t(`${prefix}.buildingPolygon`, { ns: "views/settings" })}
              </Button>

              {floorNumbers.map((number, index) => (
                <div key={index} className="flex flex-wrap gap-1.5">
                  <Input
                    aria-label={t(`${prefix}.floorNumber`, {
                      ns: "views/settings",
                    })}
                    type="number"
                    min={0}
                    placeholder={t(`${prefix}.floorNumber`, {
                      ns: "views/settings",
                    })}
                    value={number}
                    onChange={(event) =>
                      changeFloorNumber(index, event.target.value)
                    }
                    className="w-28"
                  />
                  <Button
                    type="button"
                    variant={
                      activePolygonIndex === index + 1 ? "default" : "outline"
                    }
                    size="sm"
                    onClick={() => setActivePolygonIndex(index + 1)}
                  >
                    {t(`${prefix}.drawFloor`, { ns: "views/settings" })}
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={t("button.delete", { ns: "common" })}
                    onClick={() => removeFloor(index)}
                  >
                    <LuTrash2 className="size-4" />
                  </Button>
                </div>
              ))}

              <Button
                type="button"
                variant="outline"
                size="sm"
                className="w-full"
                onClick={addFloor}
              >
                <LuPlus className="mr-1.5 size-4" />
                {t(`${prefix}.addFloor`, { ns: "views/settings" })}
              </Button>
            </div>

            {areaIncomplete && (
              <p className="text-xs text-destructive">
                {t(`${prefix}.areaIncomplete`, { ns: "views/settings" })}
              </p>
            )}
            {floorIncomplete && (
              <p className="text-xs text-destructive">
                {t(`${prefix}.floorIncomplete`, { ns: "views/settings" })}
              </p>
            )}
            {floorNumbersDuplicate && (
              <p className="text-xs text-destructive">
                {t(`${prefix}.floorDuplicate`, { ns: "views/settings" })}
              </p>
            )}
            {floorNumbersMissing && (
              <p className="text-xs text-destructive">
                {t(`${prefix}.floorNumberRequired`, { ns: "views/settings" })}
              </p>
            )}
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" onClick={closeEditor}>
              {t("button.cancel", { ns: "common" })}
            </Button>
            <Button type="button" disabled={!canSave} onClick={handleSave}>
              {t("button.save", { ns: "common" })}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export default FallingObjectAreasField;
