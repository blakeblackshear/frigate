import { createContext, useContext, useState, useEffect, useMemo } from "react";
import i18next from "i18next";
import { supportedLanguageKeys } from "@/lib/const";

type LanguageProviderState = {
  language: string;
  setLanguage: (language: string) => void;
};

const initialState: LanguageProviderState = {
  language: i18next.language || "en",
  setLanguage: () => null,
};

const LanguageProviderContext =
  createContext<LanguageProviderState>(initialState);

function getSupportedLanguage(language?: string | null): string | undefined {
  if (!language || supportedLanguageKeys.includes(language)) {
    return language || undefined;
  }

  const [base] = language.split("-");
  return supportedLanguageKeys.includes(base) ? base : undefined;
}

export function LanguageProvider({
  children,
  defaultLanguage = "en",
  storageKey = "frigate-ui-language",
  ...props
}: {
  children: React.ReactNode;
  defaultLanguage?: string;
  storageKey?: string;
}) {
  const systemLanguage = useMemo(() => {
    const browserLanguage =
      typeof navigator === "undefined" ? undefined : navigator.language;
    return getSupportedLanguage(browserLanguage) ?? defaultLanguage;
  }, [defaultLanguage]);

  const [language, setLanguage] = useState(() => {
    let initialLanguage = systemLanguage;
    try {
      initialLanguage =
        getSupportedLanguage(localStorage.getItem(storageKey)) ??
        systemLanguage;
    } catch (error) {
      // eslint-disable-next-line no-console
      console.error("Error retrieving language data from storage:", error);
    }

    i18next.changeLanguage(initialLanguage);
    return initialLanguage;
  });

  useEffect(() => {
    // set document lang for smart capitalization
    document.documentElement.lang = language;

    if (language === systemLanguage) return;
    i18next.changeLanguage(language);
  }, [language, systemLanguage]);

  const value = {
    language,
    setLanguage: (language: string) => {
      localStorage.setItem(storageKey, language);
      setLanguage(language);
      window.location.reload();
    },
  };

  return (
    <LanguageProviderContext {...props} value={value}>
      {children}
    </LanguageProviderContext>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export const useLanguage = () => {
  const context = useContext(LanguageProviderContext);

  if (context === undefined)
    throw new Error("useLanguage must be used within a LanguageProvider");

  return context;
};
