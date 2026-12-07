import { getRealtimeSnapshot } from "../../generated/rest/sdk.gen";
import { sdkData } from "../rest/sdk";
import { realtimeStream } from "./stream";

/**
 * Read the realtime snapshot over REST and apply it.
 *
 * @returns Whether it holds events not applied yet; the server numbers every
 *   change it announces, so without any the data the client holds is current.
 */
export async function loadRealtimeSnapshot(signal: AbortSignal): Promise<boolean> {
  const snapshot = await sdkData(getRealtimeSnapshot({ signal, throwOnError: true }));
  signal.throwIfAborted();
  const news = !realtimeStream.covers(snapshot);
  realtimeStream.applySnapshot(snapshot);
  return news;
}
