"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

/** Primary navigation with aria-current, so the active page is announced, not just coloured. */
export function Nav({ signedIn }: { signedIn: boolean }) {
  const path = usePathname();
  const links = [
    { href: "/", label: "Overview", active: path === "/" },
    ...(signedIn ? [{ href: "/me", label: "Profile", active: path === "/me" }] : []),
  ];
  return (
    <nav className="nav" aria-label="Main">
      {links.map((l) => (
        <Link key={l.href} href={l.href} aria-current={l.active ? "page" : undefined}>
          {l.label}
        </Link>
      ))}
    </nav>
  );
}
