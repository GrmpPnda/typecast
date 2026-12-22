import client from "./client";
import { Work, CreateWork, UpdateWork } from "@/types";

export async function listWorks(seriesId?: string): Promise<Work[]> {
  const params = seriesId ? { series_id: seriesId } : {};
  const { data } = await client.get<Work[]>("/works/", { params });
  return data;
}

export async function getWork(id: string): Promise<Work> {
  const { data } = await client.get<Work>(`/works/${id}`);
  return data;
}

export async function createWork(payload: CreateWork): Promise<Work> {
  const { data } = await client.post<Work>("/works/", payload);
  return data;
}

export async function updateWork(
  id: string,
  payload: UpdateWork
): Promise<Work> {
  const { data } = await client.put<Work>(`/works/${id}`, payload);
  return data;
}

export async function deleteWork(id: string): Promise<void> {
  await client.delete(`/works/${id}`);
}

/** Lock against changes. Only the author can lock or unlock, from the app. */
export async function lockWork(id: string): Promise<Work> {
  const { data } = await client.post<Work>(`/works/${id}/lock`);
  return data;
}

/** Clear this work's own lock. Locks above it still apply. */
export async function unlockWork(id: string): Promise<Work> {
  const { data } = await client.delete<Work>(`/works/${id}/lock`);
  return data;
}
