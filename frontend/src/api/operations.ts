import type { Operations } from "./generated";
import type { RequestFn } from "./context";

export function operationClient(request: RequestFn) {
  return <K extends keyof Operations>(
    operation: K,
    input: Omit<Operations[K], "response" | "errors">
  ): Promise<Operations[K]["response"]> => {
    const [method, template] = operation.split(" ");
    const { path, query, body } = input as {
      path?: Record<string, string | number>;
      query?: Record<string, unknown>;
      body?: unknown;
    };
    const url = template.replace(/\{([^}]+)\}/g, (_, key: string) => {
      if (path?.[key] == null) throw new Error("Missing path parameter " + key);
      return encodeURIComponent(path[key]);
    });
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query ?? {})) {
      for (const item of Array.isArray(value) ? value : [value]) {
        if (item != null) params.append(key, String(item));
      }
    }
    return request(url + (params.size ? "?" + params : ""), {
      method,
      body: body instanceof FormData || body instanceof Blob ? body : JSON.stringify(body)
    });
  };
}
