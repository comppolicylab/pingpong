import { handleErrorWithSentry, replayIntegration } from '@sentry/sveltekit';
import * as Sentry from '@sentry/sveltekit';
import { OPEN_ACCESS_PATH_PREFIX } from '#lib/stores/openAccess.ts';

const SENTRY_DSN = import.meta.env.VITE_SENTRY_DSN;
const isOpenAccess = window.location.pathname.startsWith(OPEN_ACCESS_PATH_PREFIX);

if (SENTRY_DSN) {
	Sentry.init({
		dsn: SENTRY_DSN,
		tracesSampleRate: 1.0,
		dataCollection: { userInfo: false },

		// This sets the sample rate to be 10%. You may want this to be 100% while
		// in development and sample at a lower rate in production
		replaysSessionSampleRate: 0.1,

		// If the entire session is not sampled, use the below sample rate to sample
		// sessions when an error occurs.
		replaysOnErrorSampleRate: 1.0,

		// If you don't want to use Session Replay, just remove the line below:
		integrations: isOpenAccess ? [] : [replayIntegration()]
	});
}

// If you have a custom error handler, pass it to `handleErrorWithSentry`
export const handleError = handleErrorWithSentry();
