import { useIsVahtaRole } from "@/hooks/use-is-vahta-role";
import { ReactNode } from "react";
import { ThemeProvider } from "@/context/theme-provider";
import { ApiProvider } from "@/api";
import { IconContext } from "react-icons";
import { TooltipProvider } from "@/components/ui/tooltip";
import { StatusBarMessagesProvider } from "@/context/statusbar-provider";
import { LanguageProvider } from "./language-provider";
import { StreamingSettingsProvider } from "./streaming-settings-provider";
import { AuthProvider } from "./auth-context";

type TProvidersProps = {
  children: ReactNode;
};

export function RoleThemeProvider({ children }: TProvidersProps) {
  const vahta = useIsVahtaRole();
  const storageKey = vahta ? "frigate-ui-theme-vahta" : "frigate-ui-theme";

  return (
    <ThemeProvider
      key={storageKey}
      storageKey={storageKey}
      defaultTheme={vahta ? "dark" : "system"}
      defaultColorScheme={vahta ? "theme-blue" : "theme-default"}
    >
      {children}
    </ThemeProvider>
  );
}

function Providers({ children }: TProvidersProps) {
  return (
    <AuthProvider>
      <ApiProvider>
        <RoleThemeProvider>
          <LanguageProvider>
            <TooltipProvider>
              <IconContext.Provider value={{ size: "20" }}>
                <StatusBarMessagesProvider>
                  <StreamingSettingsProvider>
                    {children}
                  </StreamingSettingsProvider>
                </StatusBarMessagesProvider>
              </IconContext.Provider>
            </TooltipProvider>
          </LanguageProvider>
        </RoleThemeProvider>
      </ApiProvider>
    </AuthProvider>
  );
}

export default Providers;
