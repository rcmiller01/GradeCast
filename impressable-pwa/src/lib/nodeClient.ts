import { API_BASE_URL } from '../api/nodeApi';

interface Response<T> {
    data: T;
}

export const nodeClient = {
    get: async <T>(url: string): Promise<Response<T>> => {
        const response = await fetch(`${API_BASE_URL}${url}`);
        if (!response.ok) {
            throw new Error(`API call failed: ${response.statusText}`);
        }
        const data = await response.json();
        return { data };
    },

    post: async <T>(url: string, body?: unknown): Promise<Response<T>> => {
        const response = await fetch(`${API_BASE_URL}${url}`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(body),
        });
        if (!response.ok) {
            throw new Error(`API call failed: ${response.statusText}`);
        }
        const data = await response.json();
        return { data };
    },
};
