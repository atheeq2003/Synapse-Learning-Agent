import { Button } from "@/components/ui/button";
import { oauthStartUrl, type OAuthProvider } from "@/lib/api";

const NAMES: Record<OAuthProvider, string> = { github: "GitHub", google: "Google" };

/** One button per provider this instance has on, and none otherwise. */
export function OAuthButtons({ providers }: { providers: readonly OAuthProvider[] }) {
  if (providers.length === 0) return null;
  return (
    <div className="space-y-2">
      {providers.map((provider) => (
        <Button key={provider} asChild variant="outline" className="w-full">
          <a href={oauthStartUrl(provider)}>Continue with {NAMES[provider]}</a>
        </Button>
      ))}
      <p className="text-center text-xs text-muted-foreground">or use your email</p>
    </div>
  );
}
