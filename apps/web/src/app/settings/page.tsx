"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { SaveIcon } from "lucide-react";
import { fetchSettings, saveSettings } from "@/lib/api";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { notify } from "@/lib/notify";
import { PageShell } from "@/components/page-shell";
import { RoutingEditor } from "@/components/routing-editor";
import { UsageEstimateEditor } from "@/components/usage-estimate-editor";
import { CapabilityPanel } from "@/components/capability-panel";
import { GovernanceMode } from "@/components/governance-mode";
import { AgentSwitches } from "@/components/agent-switches";


export default function SettingsPage() {
  const [loading, setLoading] = useState(true);
  const [systemPrompt, setSystemPrompt] = useState("");
  // Claude uses the subscription; the persisted `tapie` slot now uses AI Route.
  const authMode = "pro";
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const loadState = useRef({ mounted: false, request: 0 });

  const load = useCallback(() => {
    const request = ++loadState.current.request;
    return fetchSettings().then(
      (settings) => {
        if (!loadState.current.mounted || loadState.current.request !== request) return;
        setLoading(false);
        setSystemPrompt(settings.system_prompt);
      },
      (e) => {
        if (!loadState.current.mounted || loadState.current.request !== request) return;
        setLoading(false);
        setError(String(e));
      },
    );
  }, []);

  useEffect(() => {
    const state = loadState.current;
    state.mounted = true;
    void load();
    return () => {
      state.mounted = false;
      state.request++;
    };
  }, [load]);

  const save = async () => {
    setSaving(true);
    try {
      const stored = await saveSettings({
        system_prompt: systemPrompt,
        auth_mode: authMode,
      });
      setSystemPrompt(stored.system_prompt);
      setError(null);
      setDirty(false);
      notify.success("저장됨", "다음 턴부터 적용됩니다.");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <PageShell
      title="설정"
      description="여기서 바꾼 값은 재시작 없이 다음 턴부터 적용됩니다."
    >
      {error ? (
        <Alert variant="destructive">
          <AlertTitle>저장하지 못했습니다</AlertTitle>
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}

      <Tabs defaultValue="routing">
        <TabsList className="grid w-full grid-cols-3 group-data-horizontal/tabs:h-auto [&_[role=tab]]:min-h-10 sm:w-fit sm:grid-cols-6">
          <TabsTrigger value="routing">라우팅</TabsTrigger>
          <TabsTrigger value="agents">CLI</TabsTrigger>
          <TabsTrigger value="prompt">시스템 프롬프트</TabsTrigger>
          <TabsTrigger value="usage">사용량</TabsTrigger>
          <TabsTrigger value="capabilities">MCP · 스킬</TabsTrigger>
          <TabsTrigger value="permissions">권한</TabsTrigger>
        </TabsList>

        <TabsContent value="routing">
          <RoutingEditor />
        </TabsContent>

        <TabsContent value="agents">
          {/* Its own save, like the permissions switch: which CLIs exist at
              all decides where the next turn goes. */}
          <AgentSwitches />
        </TabsContent>

        <TabsContent value="prompt">
          {loading ? <Skeleton className="h-48 w-full" /> : <FieldGroup>
            <Field>
              <FieldLabel htmlFor="system-prompt">모든 에이전트에 덧붙일 지시</FieldLabel>
              <Textarea
                id="system-prompt"
                value={systemPrompt}
                onChange={(event) => {
                  setSystemPrompt(event.target.value);
                  setDirty(true);
                }}
                placeholder="예: 답변은 한국어로, 코드 설명은 짧게."
                className="min-h-48"
              />
              <FieldDescription>
                각 CLI의 자기 시스템 프롬프트 뒤에 붙습니다. 비워두면 AnA는 아무 말도 얹지
                않습니다.
              </FieldDescription>
            </Field>
          </FieldGroup>}
          <Button className="mt-3" size="sm" onClick={() => void save()} disabled={saving || loading || !dirty}>
            <SaveIcon data-icon="inline-start" />
            {saving ? "저장 중…" : "시스템 프롬프트 저장"}
          </Button>
        </TabsContent>

        <TabsContent value="usage">
          <UsageEstimateEditor />
        </TabsContent>

        <TabsContent value="capabilities">
          <CapabilityPanel />
        </TabsContent>

        <TabsContent value="permissions">
          {/* Its own save, like the routing ladder: a switch that decides
              whether anything gets asked at all should not be waiting on the
              header's save button. */}
          <GovernanceMode />
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}
