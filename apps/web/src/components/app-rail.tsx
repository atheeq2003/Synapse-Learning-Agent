"use client";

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
}: {
  pathname: string;
  layout: "rail" | "bar";
}) {
  return ITEMS.map(({ href, label, icon: Icon }) => {
    const active = isActive(pathname, href);
    return (
      <Link
        key={href}
        href={href}
        title={label}
        aria-label={label}
        aria-current={active ? "page" : undefined}
        className={cn(
          "flex size-10 items-center justify-center rounded-md text-muted-foreground hover:bg-muted",
          layout === "bar" && "flex-1",
          active && "bg-muted text-primary",
        )}
      >
        <Icon className="size-5" aria-hidden />
      </Link>
    );
  });
}

function NewTopicButton() {
  const { openNewTopic } = useNewTopic();
  return (
    <button
      type="button"
      title="New topic (N)"
      aria-label="New topic"
      onClick={openNewTopic}
      className="flex size-10 items-center justify-center rounded-md bg-primary text-primary-foreground hover:bg-primary/90"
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
  return (
    <>
      <nav
        aria-label="Main"
        className="fixed inset-y-0 left-0 hidden w-app-rail-width flex-col items-center gap-1 border-r border-border bg-background py-3 md:flex"
      >
        <div className="flex flex-1 flex-col items-center gap-1">
          <NewTopicButton />
          <NavItems pathname={pathname} layout="rail" />
        </div>
        <ThemeToggle />
        <UserMenu email={email} onSignedOut={onSignedOut} />
      </nav>
      <nav
        aria-label="Main (mobile)"
        className="fixed inset-x-0 bottom-0 flex items-center gap-1 border-t border-border bg-background px-2 py-1 md:hidden"
      >
        <NewTopicButton />
        <NavItems pathname={pathname} layout="bar" />
        <ThemeToggle />
        <UserMenu email={email} onSignedOut={onSignedOut} />
      </nav>
    </>
  );
}
