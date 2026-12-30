// Runs before the page is drawn, so a menu that was made small never flashes.
document.documentElement.toggleAttribute('data-small-menu', localStorage.getItem('menu') === 'small');
