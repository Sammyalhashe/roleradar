<script lang="ts">
  import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query'
  import Dashboard from './components/Dashboard.svelte'

  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: 5_000, retry: 1, refetchOnWindowFocus: false } },
  })
</script>

<QueryClientProvider {client}>
  <Dashboard />
</QueryClientProvider>
