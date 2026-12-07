import Link from "next/link";

export default function NotFound() {
  return (
    <section className="panel lost">
      <p className="lost-code" aria-hidden="true">404</p>
      <h1>Not in the inventory</h1>
      <p className="muted">That release, silo or job doesn&apos;t exist.</p>
      <Link className="btn btn-neutral" href="/">
        ← Back to overview
      </Link>
    </section>
  );
}
