import { DarkHeader } from "../../components/DarkHeader";
import { Panel } from "../../components/Panel";
import { RepoGridSkeleton } from "../../components/RepoGridSkeleton";

export default function Loading() {
  return (
    <main className="flex min-h-screen w-full flex-col bg-bg-dark">
      <DarkHeader title="Your repos" />
      <Panel>
        <RepoGridSkeleton />
      </Panel>
    </main>
  );
}
