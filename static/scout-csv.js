/* Shared, device-local CSV reader for Scout imports. */
window.ValuCastCSV = {
    parse(text) {
        const input = text.replace(/^\uFEFF/, '');
        const rows = [];
        let row = [], field = '', quoted = false, closed = false;
        function finishRow() {
            row.push(field);
            if (row.some(value => value.trim())) rows.push(row);
            row = [];
            field = '';
            closed = false;
        }
        for (let i = 0; i < input.length; i++) {
            const c = input[i];
            if (quoted) {
                if (c !== '"') field += c;
                else if (input[i + 1] === '"') { field += '"'; i++; }
                else { quoted = false; closed = true; }
                continue;
            }
            if (c === ',') { row.push(field); field = ''; closed = false; }
            else if (c === '\r' || c === '\n') {
                if (c === '\r' && input[i + 1] === '\n') i++;
                finishRow();
            } else if (c === '"' && !field && !closed) quoted = true;
            else if (closed || c === '"') throw new Error('Invalid CSV quotation.');
            else field += c;
        }
        if (quoted) throw new Error('A quoted CSV field is missing its closing quote.');
        finishRow();
        return rows;
    },
};
