"use client";

import { useIsDemo } from "@/components/demo-context";
import { DEMO_WRITE_TOOLTIP } from "@/lib/demo";
import {
  Brain,
  LayoutDashboard,
  Network,
  Plus,
  RotateCw,
  Settings,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { useNewTopic } from "@/components/new-topic-provider";
import { useReviewDue } from "@/hooks/use-review-due";
import { ThemeToggle } from "@/components/theme-toggle";
import { UserMenu } from "@/components/user-menu";
import { cn } from "@/lib/utils";

const ITEMS = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard },
  { href: "/topics", label: "Topics", icon: Network },
  { href: "/review", label: "Review", icon: RotateCw },
  { href: "/memory", label: "Memory", icon: Brain },
  { href: "/settings", label: "Settings", icon: Settings },
] as const;

export function isActive(pathname: string, href: string): boolean {
  return href === "/"
    ? pathname === "/"
    : pathname === href || pathname.startsWith(`${href}/`);
}

function NavItems({
  pathname,
  layout,
  reviewsDue,
}: {
  pathname: string;
  layout: "rail" | "bar";
  reviewsDue: number;
}) {
  return ITEMS.map(({ href, label, icon: Icon }) => {
    const active = isActive(pathname, href);
    // The badge shows the due count on Review and hides when nothing is due.
    const badge = href === "/review" && reviewsDue > 0 ? reviewsDue : null;
    return (
      <Link
        key={href}
        href={href}
        title={label}
        aria-label={badge === null ? label : `${label}, ${badge} due`}
        aria-current={active ? "page" : undefined}
        className={cn(
          "relative flex size-10 items-center justify-center rounded-md text-muted-foreground hover:bg-muted",
          layout === "bar" && "flex-1",
          active && "bg-muted text-primary",
        )}
      >
        <Icon className="size-5" aria-hidden />
        {badge !== null && (
          <span
            data-testid="review-badge"
            aria-hidden
            className="absolute -right-0.5 -top-0.5 min-w-4 rounded-full bg-primary px-1 text-center text-[10px] font-medium leading-4 text-primary-foreground"
          >
            {badge}
          </span>
        )}
      </Link>
    );
  });
}

function NewTopicButton() {
  const { openNewTopic } = useNewTopic();
  const demo = useIsDemo();
  return (
    <button
      type="button"
      title={demo ? DEMO_WRITE_TOOLTIP : "New topic (N)"}
      aria-label="New topic"
      disabled={demo}
      onClick={openNewTopic}
      className="flex size-10 items-center justify-center rounded-md bg-primary text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
    >
      <Plus className="size-5" aria-hidden />
    </button>
  );
}

/** Left rail from 768px up; a bottom bar below that. Both hold the same five places. */
export function AppRail({
  email,
  onSignedOut,
}: {
  email: string;
  onSignedOut: () => void;
}) {
  const pathname = usePathname();
  const reviewsDue = useReviewDue(pathname);
  return (
    <>
      <nav
        aria-label="Main"
        className="fixed inset-y-0 left-0 hidden w-app-rail-width flex-col items-center gap-1 border-r border-border bg-background py-3 md:flex"
      >
        <div className="flex flex-1 flex-col items-center gap-1">
          <NewTopicButton />
          <NavItems pathname={pathname} layout="rail" reviewsDue={reviewsDue} />
        </div>
        <ThemeToggle />
        <UserMenu email={email} onSignedOut={onSignedOut} />
      </nav>
      <nav
        aria-label="Main (mobile)"
        className="fixed inset-x-0 bottom-0 flex items-center border-t border-border bg-background px-1 py-1 md:hidden"
      >
        {/* Seven 44px targets fill a 320px screen; the theme choice lives on the settings page. */}
        <NewTopicButton />
        <NavItems pathname={pathname} layout="bar" reviewsDue={reviewsDue} />
        <UserMenu email={email} onSignedOut={onSignedOut} />
      </nav>
    </>
  );
}
