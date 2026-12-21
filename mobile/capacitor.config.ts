import type { CapacitorConfig } from '@capacitor/cli'

const serverUrl = process.env.ROLERADAR_URL
if (!serverUrl) {
  throw new Error('ROLERADAR_URL is not set. Export the RoleRadar site URL, e.g. ROLERADAR_URL=https://roleradar.example.com')
}

const config: CapacitorConfig = {
  appId: 'xyz.salh.roleradar',
  appName: 'RoleRadar',
  webDir: 'www',
  backgroundColor: '#09090b',
  server: {
    url: serverUrl,
    errorPath: 'index.html',
    allowNavigation: ['*.cloudflareaccess.com', 'auth.salh.xyz'],
  },
  plugins: {
    StatusBar: { style: 'DARK', backgroundColor: '#09090b' },
  },
}

export default config
