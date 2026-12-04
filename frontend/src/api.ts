import type { VerifyInput, VerifyResponse } from "./types";

export async function verify(input: VerifyInput): Promise<VerifyResponse> {
  const body = new FormData();
  if (input.kind === "file") body.append("file", input.file);
  else body.append("sample", input.sample);

  let res: Response;
  try {
    res = await fetch("/api/verify", { method: "POST", body });
  } catch {
    throw new Error("Could not reach the ProofSheet service.");
  }
  if (!res.ok) {
    let detail = `Request failed (HTTP ${res.status}).`;
    try {
      const j = await res.json();
      if (j && typeof j.detail === "string") detail = j.detail;
    } catch {
      /* keep default message */
    }
    throw new Error(detail);
  }
  return (await res.json()) as VerifyResponse;
}
