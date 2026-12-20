// The service worker only makes the toolbar button open the side panel. It sleeps most of the time, so everything
// that has to stay awake (the live connection to the app) lives in the side panel page.
import { chromeApi } from "./chrome";

void chromeApi.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
