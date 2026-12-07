"use client"; // Error boundaries must be Client Components

import { useEffect } from "react";

// Next.js 16 passes `retry` (re-fetch + re-render the segment).
export default function ErrorPage({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);
  return (
    <section className="banner tone-bad" role="alert">
      <h2>Something went wrong rendering this page</h2>
      <p>The data may be incomplete. No action was taken on any silo.</p>
      <div className="actions-row">
        <button type="button" className="btn btn-neutral" onClick={() => retry()}>
          Try again
        </button>
      </div>
    </section>
  );
}
