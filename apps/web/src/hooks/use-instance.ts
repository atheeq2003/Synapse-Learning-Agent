import { useEffect, useState } from "react";

import { api, type Instance } from "@/lib/api";

/** What this instance offers (`GET /v1/instance`); null until it answers or if it cannot. */
export function useInstance(): Instance | null {
  const [instance, setInstance] = useState<Instance | null>(null);
  useEffect(() => {
    let live = true;
    void api()
      .instance()
      .then((result) => {
        if (live && result.ok) setInstance(result.data);
      });
    return () => {
      live = false;
    };
  }, []);
  return instance;
}
