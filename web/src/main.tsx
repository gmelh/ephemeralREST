import { render } from 'preact';
import { App } from './app';
import { startTextSize } from './look';
import { startTheme } from './theme';

startTheme();
startTextSize();
render(<App />, document.getElementById('app')!);
