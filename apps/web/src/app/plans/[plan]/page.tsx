import { PlanScreen } from "@/components/plans/plan-screen";
import { SignedInPage } from "@/components/signed-in-page";

export default function PlanPage() {
  return (
    <SignedInPage>
      <PlanScreen />
    </SignedInPage>
  );
}
