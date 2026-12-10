import { useEffect, useState } from "react";

import { api } from "@/lib/api";

/**
 * How many reviews are due now (`GET /v1/reviews/summary`); 0 until it answers or if it cannot.
 * It is read again on every route change, so the badge is current after a session ends.
 */
export function useReviewDue(pathname: string): number {
  const [due, setDue] = useState(0);
  useEffect(() => {
    let live = true;
    void api()
      .reviewSummary()
      .then((result) => {
        if (live && result.ok) setDue(result.data.due);
      })
      .catch(() => {
        // The badge stays at 0 when the count cannot be read.
      });
    return () => {
      live = false;
    };
  }, [pathname]);
  return due;
}
