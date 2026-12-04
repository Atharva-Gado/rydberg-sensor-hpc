function load_openems()
    % Normal package loading remains the default for the original container.
    % A user-owned extracted installation can supply its package paths explicitly.
    package_paths = getenv('OPENEMS_OCTAVE_PATH');
    if isempty(package_paths)
        pkg load csxcad;
        pkg load openems;
    else
        paths = strsplit(package_paths, pathsep());
        addpath(paths{:});
    end
end
