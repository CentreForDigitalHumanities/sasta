from rest_framework import permissions


class IsAdminOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return request.user.is_staff or request.user.is_superuser


class IsCorpusOwner(permissions.BasePermission):
    def has_object_permission(self, request, view, obj):
        return obj.user == request.user or request.user.is_superuser


class IsCorpusChildOwner(permissions.BasePermission):
    def has_object_permission(self, request, view, obj):
        corpus = obj.corpus
        return corpus.user == request.user or request.user.is_superuser
