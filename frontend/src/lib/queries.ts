import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
import { api, type JobsQuery } from '../api/client'
import type { JobRating, JobStatus, SyncRequest } from '../api/types'
import { syncRefetchInterval } from './syncPolling'

export const queryKeys = {
  status: ['status'] as const,
  me: ['me'] as const,
  settings: ['settings'] as const,
  systemSettings: ['system-settings'] as const,
  applicantProfile: ['applicant-profile'] as const,
  resumes: ['resumes'] as const,
  resumeDefaults: ['resume-defaults'] as const,
  jobs: (resumeId: number) => ['jobs', resumeId] as const,
  jobList: (resumeId: number, query: JobsQuery) => ['jobs', resumeId, 'list', query] as const,
  job: (resumeId: number, jobId: number) => ['jobs', resumeId, 'detail', jobId] as const,
  prep: (resumeId: number, jobId: number) => ['prep', resumeId, jobId] as const,
  contacts: (jobId: number) => ['contacts', jobId] as const,
  coverLetter: (resumeId: number, jobId: number) => ['cover-letter', resumeId, jobId] as const,
  applyKit: (resumeId: number, jobId: number) => ['apply-kit', resumeId, jobId] as const,
  compare: (jobId: number, a: number, b: number) => ['compare', jobId, a, b] as const,
  companies: ['companies'] as const,
  providers: ['providers'] as const,
  providerTypes: ['provider-types'] as const,
  providerLogin: (id: number) => ['provider-login', id] as const,
  sync: ['sync', 'latest'] as const,
}

export function useStatus() {
  return createQuery(() => ({ queryKey: queryKeys.status, queryFn: api.status }))
}

export function useMe() {
  return createQuery(() => ({ queryKey: queryKeys.me, queryFn: api.me, staleTime: Infinity }))
}

export function useResumes() {
  return createQuery(() => ({ queryKey: queryKeys.resumes, queryFn: api.resumes }))
}

export function useLatestSync() {
  return createQuery(() => ({
    queryKey: queryKeys.sync,
    queryFn: api.latestSync,
    refetchInterval: (query) => syncRefetchInterval(query.state.data),
  }))
}

export function useStartSync() {
  const client = useQueryClient()
  return createMutation(() => ({
    mutationFn: (body: SyncRequest) => api.startSync(body),
    onSuccess: (run) => {
      client.setQueryData(queryKeys.sync, run)
      void client.invalidateQueries({ queryKey: queryKeys.status })
    },
  }))
}

export function useInvalidateAfterSync() {
  const client = useQueryClient()
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ['jobs'] }),
      client.invalidateQueries({ queryKey: queryKeys.resumes }),
      client.invalidateQueries({ queryKey: queryKeys.companies }),
      client.invalidateQueries({ queryKey: queryKeys.status }),
    ])
}

export function useSetJobStatus() {
  const client = useQueryClient()
  return createMutation(() => ({
    mutationFn: ({ resumeId, jobId, status }: { resumeId: number; jobId: number; status: JobStatus }) =>
      api.setJobStatus(resumeId, jobId, status),
    onSuccess: (detail, { resumeId, jobId }) => {
      client.setQueryData(queryKeys.job(resumeId, jobId), detail)
      void client.invalidateQueries({ queryKey: queryKeys.jobs(resumeId) })
      void client.invalidateQueries({ queryKey: queryKeys.resumes })
    },
  }))
}

export function useSetJobFeedback() {
  const client = useQueryClient()
  return createMutation(() => ({
    mutationFn: ({ resumeId, jobId, rating, comment }: { resumeId: number; jobId: number; rating: JobRating | null; comment: string }) =>
      api.setJobFeedback(resumeId, jobId, rating, comment),
    onSuccess: (detail, { resumeId, jobId }) => {
      client.setQueryData(queryKeys.job(resumeId, jobId), detail)
      void client.invalidateQueries({ queryKey: queryKeys.jobs(resumeId) })
      void client.invalidateQueries({ queryKey: queryKeys.resumes })
    },
  }))
}
