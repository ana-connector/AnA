"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { PlusIcon, TrashIcon } from "lucide-react";
import {
  ApiError,
  deleteSecret,
  fetchSecrets,
  revealSecret,
  saveSecret,
  type SecretRow,
} from "@/lib/api";
import { timeAgo, timeExact } from "@/lib/format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { notify } from "@/lib/notify";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { PageShell } from "@/components/page-shell";
import KeyReveal from "@/components/react-bits/KeyReveal";

function SecretValue({ row }: { row: SecretRow }) {
  const [state, setState] = useState<{ value: string; loading: boolean; error: string | null }>({ value: "", loading: true, error: null });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void revealSecret(row.scope, row.name, controller.signal).then(
      (value) => { if (!controller.signal.aborted) setState({ value, loading: false, error: null }); },
      (cause) => {
        if (controller.signal.aborted) return;
        const status = cause instanceof ApiError ? cause.status : 0;
        setState({ value: "", loading: false, error: status === 409
          ? "암호화 키가 바뀌었거나 없어졌습니다. 값을 다시 저장하세요."
          : status === 404 ? "시크릿이 삭제됐습니다." : "값을 불러오지 못했습니다." });
      },
    );
    return () => controller.abort();
  }, [row.scope, row.name, attempt]);
  return <div className="flex flex-col gap-2" aria-busy={state.loading}>
    <KeyReveal value={state.value} label={row.name} mode="hold" hideAfter={5000}
      disabled={state.loading || Boolean(state.error)} background="var(--card)" color="var(--card-foreground)"
      onCopyError={() => notify.error("복사하지 못했습니다")} />
    {state.loading && <span role="status" className="text-xs text-muted-foreground">불러오는 중…</span>}
    {state.error && <div className="flex items-center gap-2">
      <span role="alert" className="text-xs text-destructive">{state.error}</span>
      <Button type="button" size="sm" variant="outline" onClick={() => {
        setState({ value: "", loading: true, error: null }); setAttempt((value) => value + 1);
      }}>다시 시도</Button>
    </div>}
  </div>;
}

export default function SecretsPage() {
  const [secrets, setSecrets] = useState<SecretRow[] | null>(null);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [scope, setScope] = useState("global");
  const [error, setError] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<SecretRow | null>(null);
  // Whether what is stored here survives a restart. It does not when
  // ANA_SECRET_KEY is unset: the cipher takes a random key per process.
  const [keyPersistent, setKeyPersistent] = useState(true);
  const loadState = useRef({ mounted: false, request: 0 });

  const refresh = useCallback(() => {
    const request = ++loadState.current.request;
    return fetchSecrets().then(
      (body) => {
        if (!loadState.current.mounted || loadState.current.request !== request) return;
        setSecrets(body.secrets);
        setKeyPersistent(body.keyPersistent);
        setError(null);
      },
      (e) => {
        if (!loadState.current.mounted || loadState.current.request !== request) return;
        setSecrets([]);
        setError(String(e));
      },
    );
  }, []);

  useEffect(() => {
    const state = loadState.current;
    state.mounted = true;
    void refresh();
    return () => {
      state.mounted = false;
      state.request++;
    };
  }, [refresh]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim() || !value) return;
    try {
      await saveSecret({ name: name.trim(), value, scope: scope.trim() || "global" });
    } catch (cause) {
      const status = cause instanceof ApiError ? cause.status : 0;
      setError(
        status === 422
          ? "이름은 환경변수 형식이어야 합니다 (영문자/숫자/밑줄, 숫자로 시작 불가)"
          : `저장하지 못했습니다: ${cause instanceof Error ? cause.message : String(cause)}`
      );
      return;
    }
    notify.success(`${name.trim()} 저장됨`, "다음 턴부터 두 CLI의 환경변수로 주입됩니다.");
    // Cleared immediately: the value is never echoed back by the server, and
    // leaving it in the field is one more place it can be seen.
    setName("");
    setValue("");
    setError(null);
    void refresh();
  };

  const remove = async (row: SecretRow) => {
    setPendingDelete(null);
    try {
      await deleteSecret(row.scope, row.name);
      notify.success(`${row.name} 삭제됨`);
    } catch (cause) {
      notify.error("삭제하지 못했습니다", cause instanceof Error ? cause.message : String(cause));
    }
    void refresh();
  };

  const invalidName = name.length > 0 && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name);

  return (
    <PageShell
      title="시크릿"
      description="등록한 값은 두 CLI의 환경변수로 주입됩니다. 그 값을 그대로 밖으로 내보내는 명령은 게이트가 차단하고, 감사 로그에는 마스킹해 기록합니다."
    >
      <Alert>
        <AlertTitle>저장한 값을 다시 볼 수 있습니다</AlertTitle>
        <AlertDescription>
          목록에서 값을 불러온 뒤 보기 버튼을 누르고 있는 동안 표시됩니다.
        </AlertDescription>
      </Alert>

      <Card>
        <CardHeader>
          <CardTitle>시크릿 추가</CardTitle>
          <CardDescription>에이전트에게는 이름만 알려주면 됩니다.</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={submit}>
            <FieldGroup>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field data-invalid={invalidName || undefined}>
                  <FieldLabel htmlFor="secret-name">이름</FieldLabel>
                  <Input
                    id="secret-name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="GITHUB_TOKEN"
                    aria-invalid={invalidName || undefined}
                    className="font-mono"
                  />
                  <FieldDescription>
                    {invalidName
                      ? "영문자/숫자/밑줄만, 숫자로 시작할 수 없습니다."
                      : "주입될 환경변수 이름"}
                  </FieldDescription>
                </Field>

                <Field>
                  <FieldLabel htmlFor="secret-scope">스코프</FieldLabel>
                  <Input
                    id="secret-scope"
                    value={scope}
                    onChange={(e) => setScope(e.target.value)}
                    placeholder="global"
                    className="font-mono"
                  />
                  <FieldDescription>global = 모든 대화, 그 외 = 해당 프로젝트</FieldDescription>
                </Field>
              </div>

              <Field>
                <FieldLabel htmlFor="secret-value">값</FieldLabel>
                <Input
                  id="secret-value"
                  type="password"
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                  placeholder="저장 후 목록에서 다시 볼 수 있습니다"
                />
              </Field>

              {error ? (
                <Alert variant="destructive">
                  <AlertDescription>{error}</AlertDescription>
                </Alert>
              ) : null}

              <Field orientation="horizontal">
                <Button type="submit" disabled={invalidName || !name.trim() || !value}>
                  <PlusIcon data-icon="inline-start" />
                  저장
                </Button>
              </Field>
            </FieldGroup>
          </form>
        </CardContent>
      </Card>

      {!keyPersistent ? (
        <Alert variant="destructive">
          <AlertTitle>저장한 값이 재시작 후 사라집니다</AlertTitle>
          <AlertDescription>
            <code>ANA_SECRET_KEY</code>가 설정돼 있지 않아 값이 프로세스마다 새로 만들어지는
            임시 키로 암호화됩니다. 서버가 재시작되면 여기 적힌 이름은 남고 값만 읽을 수 없게
            되며, 에이전트는 키가 없다고 말합니다. <code>.env</code>에 고정 키를 넣고 다시
            시작한 뒤 값을 다시 입력하세요.
          </AlertDescription>
        </Alert>
      ) : null}

      {secrets === null ? (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      ) : secrets.length === 0 ? (
        <Empty>
          <EmptyHeader>
            <EmptyTitle>등록된 시크릿 없음</EmptyTitle>
            <EmptyDescription>위에서 추가하면 목록에 나타납니다.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>이름</TableHead>
              <TableHead className="w-32">스코프</TableHead>
              <TableHead>값</TableHead>
              <TableHead className="w-28">수정</TableHead>
              <TableHead className="w-12" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {secrets.map((row) => (
              <TableRow key={`${row.scope}/${row.name}`}>
                <TableCell className="font-mono">{row.name}</TableCell>
                <TableCell>
                  <Badge variant="secondary">{row.scope}</Badge>
                </TableCell>
                <TableCell>
                  <SecretValue key={`${row.scope}/${row.name}/${row.updated_at}`} row={row} />
                </TableCell>
                <TableCell className="text-muted-foreground">
                  <Tooltip>
                    <TooltipTrigger render={<span className="whitespace-nowrap" />}>
                      {timeAgo(row.updated_at)}
                    </TooltipTrigger>
                    <TooltipContent>{timeExact(row.updated_at)}</TooltipContent>
                  </Tooltip>
                </TableCell>
                <TableCell>
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    onClick={() => setPendingDelete(row)}
                    aria-label={`${row.name} 삭제`}
                  >
                    <TrashIcon />
                  </Button>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      {/* Deleting a credential breaks whatever was using it, and the value
          cannot be recovered from here — worth one confirmation. */}
      <AlertDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => !open && setPendingDelete(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{pendingDelete?.name} 을(를) 삭제할까요?</AlertDialogTitle>
            <AlertDialogDescription>
              이 값을 쓰던 에이전트 작업은 다음 턴부터 실패합니다. 값은 복구할 수 없고, 다시
              등록해야 합니다.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>취소</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => pendingDelete && void remove(pendingDelete)}
            >
              삭제
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </PageShell>
  );
}
