import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { SectionConfig } from "@/components/config-form/sections";
import { ConfigSectionTemplate } from "@/components/config-form/sections";
import { CameraOverridesBadge } from "@/components/config-form/sections/CameraOverridesBadge";
import { GlobalOverridesBadge } from "@/components/config-form/sections/GlobalOverridesBadge";
import { ProfileOverridesBadge } from "@/components/config-form/sections/ProfileOverridesBadge";
import type { PolygonType } from "@/types/canvas";
import { Badge } from "@/components/ui/badge";
import type { ConfigSectionData } from "@/types/configForm";
import type { ProfileState } from "@/types/profile";
import { getSectionConfig } from "@/utils/configUtil";
import { getProfileColor } from "@/utils/profileColors";
import { useDocDomain } from "@/hooks/use-doc-domain";
import { Link } from "react-router-dom";
import { LuExternalLink } from "react-icons/lu";
import useSWR from "swr";
import type { FrigateConfig } from "@/types/frigateConfig";
import Heading from "@/components/ui/heading";

export type SettingsPageProps = {
  selectedCamera?: string;
  setUnsavedChanges?: React.Dispatch<React.SetStateAction<boolean>>;
  selectedZoneMask?: PolygonType[];
  onSectionStatusChange?: (
    sectionKey: string,
    level: "global" | "camera",
    status: SectionStatus,
  ) => void;
  pendingDataBySection?: Record<string, ConfigSectionData>;
  onPendingDataChange?: (
    sectionKey: string,
    cameraName: string | undefined,
    data: ConfigSectionData | null,
  ) => void;
  profileState?: ProfileState;
  /** Callback to delete the current profile's overrides for the current section */
  onDeleteProfileSection?: (profileName: string) => void;
  profilesUIEnabled?: boolean;
  setProfilesUIEnabled?: React.Dispatch<React.SetStateAction<boolean>>;
  /** Whether a SaveAll operation is in progress */
  isSavingAll?: boolean;
  /** Callback when a section's saving state changes */
  onSectionSavingChange?: (isSaving: boolean) => void;
};

export type SectionStatus = {
  hasChanges: boolean;
  isOverridden: boolean;
  /** Where the override comes from: "global" = camera overrides global, "profile" = profile overrides base */
  overrideSource?: "global" | "profile";
  hasValidationErrors: boolean;
};

export type SingleSectionPageOptions = {
  sectionKey: string;
  level: "global" | "camera";
  sectionConfig?: SectionConfig;
  requiresRestart?: boolean;
  showOverrideIndicator?: boolean;
};

export type SingleSectionPageProps = SettingsPageProps &
  SingleSectionPageOptions;

export function SingleSectionPage({
  sectionKey,
  level,
  sectionConfig,
  requiresRestart,
  showOverrideIndicator = true,
  selectedCamera,
  setUnsavedChanges,
  onSectionStatusChange,
  pendingDataBySection,
  onPendingDataChange,
  profileState,
  onDeleteProfileSection,
  isSavingAll,
  onSectionSavingChange,
}: SingleSectionPageProps) {
  const sectionNamespace =
    level === "camera" ? "config/cameras" : "config/global";
  const { t, i18n } = useTranslation([
    sectionNamespace,
    "views/settings",
    "common",
  ]);
  const { getLocaleDocUrl } = useDocDomain();
  const [sectionStatus, setSectionStatus] = useState<SectionStatus>({
    hasChanges: false,
    isOverridden: false,
    hasValidationErrors: false,
  });
  const resolvedSectionConfig = useMemo(
    () => sectionConfig ?? getSectionConfig(sectionKey, level),
    [level, sectionConfig, sectionKey],
  );
  const sectionDocsUrl = resolvedSectionConfig.sectionDocs
    ? getLocaleDocUrl(resolvedSectionConfig.sectionDocs)
    : undefined;

  const currentEditingProfile =
    level === "camera" && selectedCamera
      ? (profileState?.editingProfile[selectedCamera] ?? null)
      : null;

  const profileColor = useMemo(
    () =>
      currentEditingProfile && profileState?.allProfileNames
        ? getProfileColor(currentEditingProfile, profileState.allProfileNames)
        : undefined,
    [currentEditingProfile, profileState?.allProfileNames],
  );

  const handleDeleteProfileSection = useCallback(() => {
    if (currentEditingProfile && onDeleteProfileSection) {
      onDeleteProfileSection(currentEditingProfile);
    }
  }, [currentEditingProfile, onDeleteProfileSection]);

  const handleSectionStatusChange = useCallback(
    (status: SectionStatus) => {
      setSectionStatus(status);
      onSectionStatusChange?.(sectionKey, level, status);
    },
    [level, onSectionStatusChange, sectionKey],
  );

  const { data: configForTitle } = useSWR<FrigateConfig>("config");
  const isFallingObjectInput =
    level === "camera" &&
    sectionKey === "detect" &&
    !!selectedCamera &&
    configForTitle?.cameras?.[selectedCamera]?.type === "falling_object";

  if (level === "camera" && !selectedCamera) {
    return (
      <div className="flex h-full items-center justify-center text-muted-foreground">
        {t("configForm.camera.noCameras", { ns: "views/settings" })}
      </div>
    );
  }

  return (
    <div className="flex size-full flex-col lg:pr-2">
      <div className="mb-5 flex flex-col gap-2">
        <div className="flex items-center justify-between gap-4">
          <div className="flex flex-col">
            <Heading as="h4">
              {isFallingObjectInput
                ? t("cameraFallingObjectInput.title", { ns: "views/settings" })
                : t(`${sectionKey}.label`, { ns: sectionNamespace })}
            </Heading>
            {isFallingObjectInput ? (
              <div className="my-1 text-sm text-muted-foreground">
                {t("cameraFallingObjectInput.description", {
                  ns: "views/settings",
                })}
              </div>
            ) : (
              i18n.exists(`${sectionKey}.description`, {
                ns: sectionNamespace,
              }) && (
                <div className="my-1 text-sm text-muted-foreground">
                  {t(`${sectionKey}.description`, { ns: sectionNamespace })}
                </div>
              )
            )}
            {(isFallingObjectInput
              ? getLocaleDocUrl("configuration/falling_object_detection")
              : sectionDocsUrl) && (
              <div className="flex items-center text-sm text-primary-variant">
                <Link
                  to={
                    isFallingObjectInput
                      ? getLocaleDocUrl(
                          "configuration/falling_object_detection",
                        )
                      : sectionDocsUrl!
                  }
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline"
                >
                  {t("readTheDocumentation", { ns: "common" })}
                  <LuExternalLink className="ml-2 inline-flex size-3" />
                </Link>
              </div>
            )}
          </div>
          {/* Desktop: badge inline next to title */}
          <div className="hidden shrink-0 sm:flex sm:flex-wrap sm:items-center sm:gap-2">
            {level === "global" && showOverrideIndicator && (
              <CameraOverridesBadge sectionPath={sectionKey} />
            )}
            {level === "camera" &&
              showOverrideIndicator &&
              sectionStatus.isOverridden &&
              selectedCamera &&
              (sectionStatus.overrideSource === "profile" &&
              currentEditingProfile ? (
                <ProfileOverridesBadge
                  sectionPath={sectionKey}
                  cameraName={selectedCamera}
                  profileName={currentEditingProfile}
                  profileFriendlyName={profileState?.profileFriendlyNames.get(
                    currentEditingProfile,
                  )}
                  profileBorderColor={profileColor?.border}
                />
              ) : (
                <GlobalOverridesBadge
                  sectionPath={sectionKey}
                  cameraName={selectedCamera}
                />
              ))}
            {sectionStatus.hasChanges && (
              <Badge
                variant="secondary"
                className="cursor-default bg-unsaved text-xs text-black hover:bg-unsaved"
              >
                {t("button.modified", {
                  ns: "common",
                  defaultValue: "Modified",
                })}
              </Badge>
            )}
          </div>
        </div>
        {/* Mobile: badge below title/description */}
        <div className="flex flex-wrap items-center gap-2 sm:hidden">
          {level === "global" && showOverrideIndicator && (
            <CameraOverridesBadge sectionPath={sectionKey} />
          )}
          {level === "camera" &&
            showOverrideIndicator &&
            sectionStatus.isOverridden &&
            selectedCamera &&
            (sectionStatus.overrideSource === "profile" &&
            currentEditingProfile ? (
              <ProfileOverridesBadge
                sectionPath={sectionKey}
                cameraName={selectedCamera}
                profileName={currentEditingProfile}
                profileFriendlyName={profileState?.profileFriendlyNames.get(
                  currentEditingProfile,
                )}
                profileBorderColor={profileColor?.border}
              />
            ) : (
              <GlobalOverridesBadge
                sectionPath={sectionKey}
                cameraName={selectedCamera}
              />
            ))}
          {sectionStatus.hasChanges && (
            <Badge
              variant="secondary"
              className="cursor-default bg-unsaved text-xs text-black hover:bg-unsaved"
            >
              {t("button.modified", { ns: "common", defaultValue: "Modified" })}
            </Badge>
          )}
        </div>
      </div>
      <ConfigSectionTemplate
        sectionKey={sectionKey}
        level={level}
        cameraName={level === "camera" ? selectedCamera : undefined}
        showOverrideIndicator={showOverrideIndicator}
        onSave={() => setUnsavedChanges?.(false)}
        showTitle={false}
        sectionConfig={resolvedSectionConfig}
        pendingDataBySection={pendingDataBySection}
        onPendingDataChange={onPendingDataChange}
        requiresRestart={requiresRestart}
        onStatusChange={handleSectionStatusChange}
        profileName={currentEditingProfile ?? undefined}
        profileFriendlyName={
          currentEditingProfile
            ? (profileState?.profileFriendlyNames.get(currentEditingProfile) ??
              currentEditingProfile)
            : undefined
        }
        profileBorderColor={profileColor?.border}
        onDeleteProfileSection={
          currentEditingProfile ? handleDeleteProfileSection : undefined
        }
        isSavingAll={isSavingAll}
        onSavingChange={onSectionSavingChange}
      />
    </div>
  );
}
