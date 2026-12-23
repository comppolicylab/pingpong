import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { sentrySvelteKit } from '@sentry/sveltekit/vite';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig, loadEnv } from 'vite';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig(({ mode }) => {
	const env = loadEnv(mode, process.cwd());
	const backendPort = env.VITE_BACKEND_PORT || '8000';
	const backendHost = `localhost:${backendPort}`;
	const frontendPort = env.VITE_FRONTEND_PORT || '5173';

	return {
		plugins: [
			sentrySvelteKit({ autoInstrument: false, autoUploadSourceMaps: false }),
			sveltekit({
				// Consult https://kit.svelte.dev/docs/integrations#preprocessors
				// for more information about preprocessors
				preprocess: vitePreprocess(),
				adapter: adapter({ fallback: 'index.html' })
			}),
			tailwindcss()
		],
		test: { include: ['src/**/*.{test,spec}.{js,ts}'] },
		server: {
			port: Number(frontendPort),
			proxy: {
				'^/api/v1/class/.*/thread/.*/audio': {
					target: `ws://${backendHost}`,
					ws: true
				},
				'/api': {
					target: `http://${backendHost}`,
					secure: false
				}
			}
		}
	};
});
