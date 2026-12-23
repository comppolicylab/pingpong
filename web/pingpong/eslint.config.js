import js from '@eslint/js';
import svelte from 'eslint-plugin-svelte';
import { defineConfig } from 'eslint/config';
import globals from 'globals';
import ts from 'typescript-eslint';
import { loadConfig } from '@sveltejs/load-config';
import prettier from 'eslint-config-prettier';

const svelteConfig = (await loadConfig('./', { traverse: false }))?.config;

export default defineConfig(
	js.configs.recommended,
	...ts.configs.recommended,
	...svelte.configs.recommended,
	prettier,
	...svelte.configs.prettier,
	{
		languageOptions: {
			ecmaVersion: 2020,
			sourceType: 'module',
			globals: {
				...globals.browser,
				...globals.node
			}
		},
		rules: {
			'@typescript-eslint/no-unused-vars': 'error',
			'no-undef': 'off',
			'no-useless-assignment': 'off'
		}
	},
	{
		files: ['**/*.svelte', '**/*.svelte.ts', '**/*.svelte.js'],
		languageOptions: {
			parserOptions: {
				projectService: true,
				extraFileExtensions: ['.svelte'],
				parser: ts.parser,
				svelteConfig
			}
		}
	},
	{
		name: 'ignores',
		ignores: [
			'.DS_Store',
			'node_modules/**',
			'.svelte-kit/**',
			'package/**',
			'build/**',
			'.env',
			'.env.*',
			'!.env.example',
			'pnpm-lock.yaml',
			'yarn.lock',
			'package-lock.json'
		]
	}
);
