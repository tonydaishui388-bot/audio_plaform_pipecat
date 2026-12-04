import { useEffect } from "react";
import { ObservatoryScreen } from "./components/ObservatoryScreen";
import { useObservatoryStore } from "./store/useObservatoryStore";
import { API_PATHS, type TaxonomyDocument } from "./types/protocol";

export default function App() {
  const store = useObservatoryStore();
  useEffect(() => {
    const api = useObservatoryStore.getState();
    let cancelled = false;
    fetch(API_PATHS.taxonomy)
      .then((response) => (response.ok ? response.json() : null))
      .then((document: TaxonomyDocument | null) => {
        if (!cancelled && document) api.setTaxonomy(document);
      })
      .catch(() => undefined);
    api.subscribe("latest", true);
    return () => {
      cancelled = true;
    };
  }, []);
  return <ObservatoryScreen state={store} actions={store} />;
}
