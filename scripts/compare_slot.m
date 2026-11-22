function compare_slot(reference_dir, silicon_dir, output_file)
    pkg load csxcad;
    pkg load openems;

    assert(exist(output_file, 'file') == 0, ...
        'Output already exists; choose a new filename.');

    [ref, gr] = ReadHDF5Dump(fullfile(reference_dir, 'E_slot.h5'));
    [sil, gs] = ReadHDF5Dump(fullfile(silicon_dir, 'E_slot.h5'));

    % Check the recorded model settings and full simulation meshes.
    cr = load(fullfile(reference_dir, 'config.mat'));
    cs = load(fullfile(silicon_dir, 'config.mat'));

    assert(strcmp(cr.case_type, 'reference'));
    assert(strcmp(cs.case_type, 'silicon'));

    names = {'L', 'gap', 'height', 'rail_width', 'eps_si', ...
             'f0', 'fc', 'mesh', 'sample_start', 'sample_stop'};

    for k = 1:numel(names)
        name = names{k};
        assert(isequal(cr.(name), cs.(name)), ...
            ['Configuration mismatch: ', name]);
    end

    assert(isequal(gr.lines, gs.lines), 'Sampling grids differ.');
    assert(isequal(ref.FD.frequency, sil.FD.frequency), ...
        'Frequencies differ.');
    assert(numel(ref.FD.frequency) == 1);

    Er = ref.FD.values{1};
    Es = sil.FD.values{1};

    assert(isequal(size(Er), size(Es)), 'Field dimensions differ.');
    assert(size(Er, 3) == 1 && size(Er, 4) == 3);
    assert(all(isfinite(Er(:))) && all(isfinite(Es(:))));

    x = gr.lines{1}(:);
    y = gr.lines{2}(:);

    assert(size(Er, 1) == numel(x) && size(Er, 2) == numel(y));
    assert(all(diff(x) > 0) && all(diff(y) > 0));

    R = sqrt(sum(abs(Er).^2, 4));
    S = sqrt(sum(abs(Es).^2, 4));
    R = R(:,:,1);
    S = S(:,:,1);

    area = (x(end)-x(1)) * (y(end)-y(1));
    assert(area > 0);

    avg = @(v) trapz(y, trapz(x, v, 1).', 1) / area;

    mr = avg(R);
    ms = avg(S);
    assert(mr > 0 && ms > 0);

    ey_ref = avg(abs(Er(:,:,1,2)));
    assert(ey_ref > 0);

    result.schema_version = 1;
    result.status = 'postprocessed_preliminary';
    result.optimization_ready = false;
    result.frequency_hz = ref.FD.frequency(1);

    result.parameters.slot_length_mm = cs.L;
    result.parameters.slot_gap_mm = cs.gap;
    result.parameters.height_mm = cs.height;
    result.parameters.rail_width_mm = cs.rail_width;
    result.parameters.silicon_relative_permittivity = cs.eps_si;

    result.metrics.mean_field_enhancement = ms / mr;
    result.metrics.peak_over_reference_mean = max(S(:)) / mr;
    result.metrics.field_cv = sqrt(avg((S-ms).^2)) / ms;
    result.metrics.ey_mean_enhancement = ...
        avg(abs(Es(:,:,1,2))) / ey_ref;
    result.metrics.reference_field_cv = ...
        sqrt(avg((R-mr).^2)) / mr;

    result.sampling.x_limits_m = [x(1), x(end)];
    result.sampling.y_limits_m = [y(1), y(end)];
    result.sampling.z_m = gr.lines{3}(1);
    result.sampling.average_method = 'area_weighted_trapezoidal';

    result.provenance.reference_directory = reference_dir;
    result.provenance.silicon_directory = silicon_dir;
    result.notes = ...
        ['Metrics only. Solver stopping criteria were reviewed manually; ', ...
         'this function does not automatically validate solver logs. ', ...
         'Mesh, boundary and time-window sensitivity remain unverified.'];

    fid = fopen(output_file, 'w');
assert(fid >= 0, 'Cannot create output file.');

fprintf(fid, '{\n');
fprintf(fid, '  "schema_version": 1,\n');
fprintf(fid, '  "status": "postprocessed_preliminary",\n');
fprintf(fid, '  "optimization_ready": false,\n');
fprintf(fid, '  "frequency_hz": %.17g,\n', result.frequency_hz);

fprintf(fid, '  "parameters": {\n');
fprintf(fid, '    "slot_length_mm": %.17g,\n', cs.L);
fprintf(fid, '    "slot_gap_mm": %.17g,\n', cs.gap);
fprintf(fid, '    "height_mm": %.17g,\n', cs.height);
fprintf(fid, '    "rail_width_mm": %.17g,\n', cs.rail_width);
fprintf(fid, '    "silicon_relative_permittivity": %.17g\n', cs.eps_si);
fprintf(fid, '  },\n');

fprintf(fid, '  "metrics": {\n');
fprintf(fid, '    "mean_field_enhancement": %.17g,\n', ...
    result.metrics.mean_field_enhancement);
fprintf(fid, '    "peak_over_reference_mean": %.17g,\n', ...
    result.metrics.peak_over_reference_mean);
fprintf(fid, '    "field_cv": %.17g,\n', result.metrics.field_cv);
fprintf(fid, '    "ey_mean_enhancement": %.17g,\n', ...
    result.metrics.ey_mean_enhancement);
fprintf(fid, '    "reference_field_cv": %.17g\n', ...
    result.metrics.reference_field_cv);
fprintf(fid, '  },\n');

fprintf(fid, '  "sampling": {\n');
fprintf(fid, '    "x_limits_m": [%.17g, %.17g],\n', x(1), x(end));
fprintf(fid, '    "y_limits_m": [%.17g, %.17g],\n', y(1), y(end));
fprintf(fid, '    "z_m": %.17g,\n', gr.lines{3}(1));
fprintf(fid, '    "average_method": "area_weighted_trapezoidal"\n');
fprintf(fid, '  },\n');

fprintf(fid, '  "notes": "Preliminary metrics; solver logs reviewed manually. Mesh, boundary and time-window sensitivity remain unverified."\n');
fprintf(fid, '}\n');
fclose(fid);

% Preserve full provenance and metadata separately.
save('-mat7-binary', [output_file, '.mat'], 'result');

    fprintf('Mean enhancement: %.6f x\n', ...
        result.metrics.mean_field_enhancement);
    fprintf('Field variation: %.3f percent\n', ...
        100 * result.metrics.field_cv);
    fprintf('Saved: %s\n', output_file);
end
