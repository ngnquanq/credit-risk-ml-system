"""Run Checkov 3.2.495 with isolated Kustomize state across directories and overlays."""

from hashlib import sha256
from pathlib import Path


def unique_prefix(original_prefix, file_path, metadata):
    prefix = original_prefix(file_path, metadata)
    if prefix is None:
        return None
    # Checkov's prefix uses only the last path segments. Separate overlays
    # such as api/prod and consumers/prod otherwise append to the same files.
    identity = sha256(str(Path(file_path).resolve()).encode()).hexdigest()
    return f"{prefix}/{identity}"


def make_isolated_run(original_run):
    def isolated_run(self, *args, **kwargs):
        # Checkov reuses one Runner instance across every entry in `directory:`.
        # When a later directory (e.g. portals/ or ml_data_mart/) has no
        # kustomization.yaml, stale metadata and the already-deleted temp dir
        # from the previous directory survive and crash `shutil.rmtree(target_dir)`.
        self.potentialBases = []
        self.potentialOverlays = []
        self.kustomizeProcessedFolderAndMeta = {}
        self.kustomizeFileMappings = {}
        self.target_folder_path = ""
        return original_run(self, *args, **kwargs)

    return isolated_run


def main() -> int:
    from checkov.kustomize.runner import Runner
    from checkov.main import Checkov

    original_prefix = Runner._get_env_or_base_path_prefix
    Runner._get_env_or_base_path_prefix = staticmethod(
        lambda file_path, metadata: unique_prefix(original_prefix, file_path, metadata)
    )
    Runner.run = make_isolated_run(Runner.run)
    return Checkov().run()


if __name__ == "__main__":
    raise SystemExit(main())
