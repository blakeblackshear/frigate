import { FilterType, SavedSearchQuery, SearchFilter } from "@/types/search";
import { getTranslatedSubLabel } from "@/utils/i18n";
import { useCallback, useState } from "react";

// Custom hook for managing suggestions
export type UseSuggestionsType = (
  filters: SearchFilter,
  allSuggestions: { [K in keyof SearchFilter]: string[] },
  searchHistory: SavedSearchQuery[],
) => ReturnType<typeof useSuggestions>;

// Define and export the useSuggestions hook
export default function useSuggestions(
  filters: SearchFilter,
  allSuggestions: { [K in keyof SearchFilter]: string[] },
  searchHistory?: SavedSearchQuery[],
) {
  const [suggestions, setSuggestions] = useState<string[]>([]);

  const updateSuggestions = useCallback(
    (value: string, currentFilterType: FilterType | null) => {
      if (currentFilterType && currentFilterType in allSuggestions) {
        const filterValue = value.split(":").pop() || "";
        // number and boolean filters hold a single value, not a list
        const current = filters[currentFilterType];
        const currentFilterValues = Array.isArray(current) ? current : [];
        setSuggestions(
          allSuggestions[currentFilterType]?.filter((item) => {
            if ((currentFilterValues as (string | number)[]).includes(item)) {
              return false;
            }

            const query = filterValue.toLowerCase();

            if (currentFilterType === "sub_labels") {
              // bird species publish scientific names as sub labels but the
              // UI shows the local common name, so match that name too while
              // the suggestion itself stays the raw filter value
              return (
                item.toLowerCase().startsWith(query) ||
                getTranslatedSubLabel(item).toLowerCase().startsWith(query)
              );
            }

            return item.toLowerCase().startsWith(query);
          }) ?? [],
        );
      } else {
        const availableFilters = Object.keys(allSuggestions).filter(
          (filter) => {
            const filterKey = filter as FilterType;
            const filterValues = filters[filterKey];
            const suggestionValues = allSuggestions[filterKey];

            if (!filterValues) return true;
            if (
              Array.isArray(filterValues) &&
              Array.isArray(suggestionValues)
            ) {
              return filterValues.length < suggestionValues.length;
            }
            return false;
          },
        );
        setSuggestions([
          ...(searchHistory?.map((search) => search.name) ?? []),
          ...availableFilters,
        ]);
      }
    },
    [filters, allSuggestions, searchHistory],
  );

  return {
    suggestions,
    updateSuggestions,
  };
}
