<script lang="ts">
  import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query'
  import Dashboard from './components/Dashboard.svelte'
  import UpdateBanner from './components/UpdateBanner.svelte'

  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: 5_000, retry: 1 } },
  })
</script>

<QueryClientProvider {client}>
  <UpdateBanner />
  <Dashboard />
</QueryClientProvider>
