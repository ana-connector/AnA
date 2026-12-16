import { DevelopmentPage } from "@/components/development-page";

export default async function Page({ params }: { params: Promise<{ workspace: string; panel: string }> }) {
  const { workspace, panel } = await params;
  return <DevelopmentPage key={workspace} workspaceId={workspace} panel={panel} />;
}
